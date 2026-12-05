"use strict";

(() => {
  const $ = (id) => document.getElementById(id);
  let state = null;
  let selected = new Set();
  let assignmentDraft = null;
  let anchor = null;
  let busy = false;
  let chatPending = false;
  let agentReady = false;
  let agentBackend = "constellation";
  let account = null;
  let accountBusy = false;
  let accountPolling = false;
  let accountTimer = null;
  let accountGeneration = 0;
  let accountUncertain = false;
  let liveActive = false;
  let polling = false;
  let disposed = false;
  let noticeTimer = null;
  let previewSequence = 0;
  let previewSource = null;
  let previewPending = false;
  let previewUnresolved = false;
  let importSession = 0;
  let recognition = null;
  let listening = false;
  let finalSpeech = "";
  let speechFailed = false;
  let speechContext = null;
  let pollingTimer = null;
  const browserId = crypto.randomUUID();
  const performanceResults = new Map();
  let performanceTimer = null;
  let performancePolling = false;
  let performanceSupported = true;
  let performanceError = "";
  let statusTicks = 0;
  let connectionInterrupted = false;
  let library = null;
  let librarySequence = 0;
  let searchSequence = 0;
  let activeSetlist = "";
  try { activeSetlist = localStorage.getItem("vocal-split-setlist") || ""; } catch { /* storage is optional */ }
  let mode = "performance";
  let settings = { font_size: 34, scroll_speed: 24, shared_alignment: "center" };
  let settingsDirty = false;
  let speedEditContext = null;
  let scrolling = false;
  let scrollFrame = null;
  let previousFrame = null;
  let scrollPosition = 0;
  let lastWrittenScroll = 0;
  let manualScrollUntil = 0;
  let manualSeekUntil = 0;
  const scrollTouches = new Set();
  let wakeLock = null;
  let editLineId = null;
  let editContext = null;
  let editDraftGeneration = 0;
  let splitDraft = null;
  let splitGeneration = 0;
  const dialogOpeners = new Map();
  const setlistRenameDrafts = new Map();
  let setupGeneration = 0;
  let libraryTab = "songs";
  let editingSetlistId = "";
  let breakDraft = null;
  let breakDraftGeneration = 0;
  let breakHold = null;
  let extendContext = null;
  const encounteredBreaks = new Set();

  function el(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined) node.textContent = text;
    return node;
  }
  function notify(text, error = false) {
    clearTimeout(noticeTimer);
    $("notice").textContent = text;
    $("notice").classList.toggle("error", error);
    $("notice").hidden = false;
    noticeTimer = setTimeout(() => { $("notice").hidden = true; }, error ? 12000 : 6500);
  }
  function saved(text) { $("save-status").textContent = text; }
  function allLines() { return state ? state.sections.flatMap((section) => section.lines) : []; }
  function isBreak(line) { return Number.isInteger(line?.break_seconds) && line.break_seconds > 0; }
  function color(value) { return /^#[0-9a-f]{6}$/i.test(value || "") ? value : "#95aa7b"; }
  function assignedVoices(line) {
    const ids = new Set(line.vocalist_ids);
    return state.vocalists.filter((singer) => ids.has(singer.id));
  }
  function alignment(value, fallback) { return ["left", "center", "right"].includes(value) ? value : fallback; }
  function singerAlignment(singer) {
    return alignment(singer.alignment, state.vocalists.indexOf(singer) % 2 ? "right" : "left");
  }
  function lineAlignment(line) {
    const voices = assignedVoices(line);
    return !voices.length ? "left" : voices.length === 1 ? singerAlignment(voices[0]) : settings.shared_alignment;
  }
  function tintAssignment(node, voices) {
    if (!voices.length) return;
    // Mix with the sheet's paper in sRGB, keeping even black/custom colors soft
    // enough for dark text. Use roster order so equivalent sets look identical.
    const tints = voices.map((singer) => {
      const hex = color(singer.color).slice(1);
      const rgb = [0, 2, 4].map((offset, index) => Math.round(
        parseInt(hex.slice(offset, offset + 2), 16) * 0.28 + [250, 248, 243][index] * 0.72,
      ));
      return `rgb(${rgb.join(", ")})`;
    });
    // Pixel stops keep the diagonal rhythm consistent on a phone or a whole
    // section. Returning to the first tint makes the repeating seam soft too.
    const stops = [...tints, tints[0]].map((tint, index) => `${tint} ${index * 32}px`);
    node.classList.add("is-assigned");
    node.style.setProperty("--assignment-fill", tints.length === 1
      ? `linear-gradient(${tints[0]}, ${tints[0]})`
      : `repeating-linear-gradient(135deg, ${stops.join(", ")})`);
  }
  function safeSource(value) {
    try { const url = new URL(value); return ["https:", "http:"].includes(url.protocol) ? url.href : null; }
    catch { return null; }
  }
  async function api(path, options = {}) {
    const response = await fetch(path, { cache: "no-store", ...options, headers: { ...(options.body ? { "Content-Type": "application/json" } : {}), ...options.headers } });
    let data;
    try { data = await response.json(); }
    catch { throw new Error(`The server returned an unreadable response (${response.status}).`); }
    if (!response.ok) {
      const error = new Error(data.error || `Request failed (${response.status}).`);
      error.status = response.status;
      throw error;
    }
    return data;
  }
  function validDocument(data) {
    return data && Number.isInteger(data.revision) && typeof data.title === "string" && typeof data.artist === "string"
      && Array.isArray(data.vocalists) && data.vocalists.every((v) => v && typeof v.id === "string" && typeof v.name === "string" && typeof v.color === "string")
      && Array.isArray(data.sections) && data.sections.every((s) => s && typeof s.id === "string" && typeof s.label === "string" && Array.isArray(s.lines)
        && s.lines.every((line) => line && typeof line.id === "string" && typeof line.text === "string"
          && (line.hidden === undefined || typeof line.hidden === "boolean")
          && (line.break_seconds === undefined || (isBreak(line) && line.break_seconds <= 1800 && line.vocalist_ids?.length === 0))
          && (line.break_auto_resume === undefined || (isBreak(line) && typeof line.break_auto_resume === "boolean"))
          && Array.isArray(line.vocalist_ids) && line.vocalist_ids.every((id) => typeof id === "string")));
  }
  function acceptState(data) {
    if (!validDocument(data)) throw new Error("The arrangement data is incomplete. Your current sheet was not replaced.");
    if (state && data.revision < state.revision) return;
    const changedSong = state && data.song_id && state.song_id !== data.song_id;
    if (changedSong) {
      pauseScroll();
      resetBreakRun();
      selected.clear();
      assignmentDraft = null;
      anchor = null;
    }
    state = data;
    reconcileBreakHold();
    if (Number.isFinite(data.scroll_speed) && (!speedEditContext || changedSong || settingsDirty)) applyScrollSpeed(data.scroll_speed);
    const ids = new Set(allLines().map((line) => line.id));
    selected = new Set([...selected].filter((id) => ids.has(id)));
    if (!ids.has(anchor)) anchor = null;
    render();
    if (changedSong) window.scrollTo({ top: 0, behavior: "instant" });
    window.dispatchEvent(new CustomEvent("vocal-split-context"));
  }
  async function conflict(error) {
    if (error.status === 409) {
      try {
        acceptState(await api("/api/state"));
        await loadLibrary();
        saved("Latest version loaded");
        notify("The arrangement changed elsewhere. The latest sheet is loaded; review it and try your change again.", true);
      } catch {
        saved("Could not reload");
        notify("The arrangement changed elsewhere, but the latest version could not be loaded. Wait for the connection before trying your change again.", true);
      }
    } else {
      saved("Change not confirmed");
      notify(`${error.message} If the connection was lost, check the sheet before trying again.`, true);
    }
  }
  async function action(name, args = {}, expectedRevision = null) {
    if (!state || busy || chatPending) return false;
    const focus = captureFocus();
    busy = true;
    saved("Saving…");
    updateControls();
    try {
      const revision = expectedRevision ?? (["update_setlist", "delete_setlist"].includes(name) && library ? library.revision : state.revision);
      const data = await api("/api/actions", { method: "POST", body: JSON.stringify({ action: name, args, expected_revision: revision }) });
      if (name === "assign_lines" || name === "new_song" || name === "import_lyrics" || name === "restore_document") assignmentDraft = null;
      acceptState(data);
      saved("All changes saved");
      await loadLibrary();
      return true;
    } catch (error) { await conflict(error); return false; }
    finally { busy = false; updateControls(); restoreFocus(focus, true); }
  }

  function captureFocus() {
    const active = document.activeElement;
    return {
      node: active,
      id: active?.id,
      key: active?.dataset?.focusKey,
      start: active && typeof active.selectionStart === "number" ? active.selectionStart : null,
      end: active && typeof active.selectionEnd === "number" ? active.selectionEnd : null,
    };
  }
  function restoreFocus(focus, onlyIfLost = false) {
    if (!focus) return;
    const active = document.activeElement;
    const sameControl = active === focus.node || (focus.id && active?.id === focus.id) || (focus.key && active?.dataset?.focusKey === focus.key);
    if (onlyIfLost && active !== document.body && !sameControl) return;
    const replacement = focus.key
      ? [...document.querySelectorAll("[data-focus-key]")].find((node) => node.dataset.focusKey === focus.key)
      : focus.id ? $(focus.id) : null;
    if (replacement && !replacement.disabled) {
      replacement.focus({ preventScroll: true });
      if (focus.start !== null && ["text", "search", "url", "textarea"].includes(replacement.type)) replacement.setSelectionRange(focus.start, focus.end);
    }
  }
  function preserveFocus(callback) {
    const focus = captureFocus();
    callback();
    restoreFocus(focus);
  }
  function render() {
    preserveFocus(() => {
      document.title = `${state.title || "Untitled song"} — Vocal Split`;
      $("song-title").value = state.title;
      $("song-artist").value = state.artist;
      $("performance-title").textContent = state.title || "Untitled song";
      $("performance-artist").textContent = state.artist;
      const source = state.source_url ? safeSource(state.source_url) : null;
      $("source-link").hidden = !source;
      if (source) $("source-link").href = source;
      else $("source-link").removeAttribute("href");
      const performed = allLines().filter((line) => !line.hidden);
      const hiddenCount = allLines().length - performed.length;
      $("line-count").textContent = `${performed.length} lines${hiddenCount ? ` · ${hiddenCount} hidden` : ""} · ${state.sections.filter((section) => section.lines.some((line) => !line.hidden)).length} sections`;
      renderSingers();
      renderSections();
      renderSelection();
      renderCollapseScope();
      renderNavigation();
    });
    updateControls();
  }
  function renderSingers() {
    $("singers").replaceChildren();
    $("singer-count").textContent = String(state.vocalists.length).padStart(2, "0");
    state.vocalists.forEach((singer) => {
      const card = el("div", "singer-card");
      const top = el("div", "singer-top");
      const swatch = el("input");
      swatch.type = "color";
      swatch.value = color(singer.color);
      swatch.setAttribute("aria-label", `Color for ${singer.name}`);
      swatch.title = "Singer color · all songs";
      swatch.dataset.focusKey = `color-${singer.id}`;
      swatch.addEventListener("change", () => { void action("update_vocalist", { id: singer.id, color: swatch.value }); });
      const name = el("input", "singer-name");
      name.value = singer.name;
      name.maxLength = 80;
      name.setAttribute("aria-label", `Rename ${singer.name}`);
      name.dataset.focusKey = `singer-${singer.id}`;
      name.addEventListener("change", () => {
        const value = name.value.trim();
        if (!value) { name.value = singer.name; notify("A vocalist needs a name.", true); }
        else if (value !== singer.name) void action("update_vocalist", { id: singer.id, name: value });
      });
      name.addEventListener("keydown", (event) => { if (event.key === "Enter") name.blur(); });
      const remove = el("button", "singer-remove", "×");
      remove.type = "button";
      remove.setAttribute("aria-label", `Remove ${singer.name}`);
      remove.addEventListener("click", () => {
        if (window.confirm(`Remove ${singer.name} and their line assignments?`)) void action("remove_vocalist", { id: singer.id });
      });
      top.append(swatch, name, remove);
      const count = allLines().filter((line) => line.vocalist_ids.includes(singer.id)).length;
      card.append(top, el("div", "singer-lines", `${count} ${count === 1 ? "line" : "lines"} assigned`));
      const alignLabel = el("label", "singer-alignment", "Lyric alignment · all songs");
      const align = el("select");
      align.dataset.singerAlignment = singer.id;
      align.dataset.focusKey = `alignment-${singer.id}`;
      align.setAttribute("aria-label", `Lyric alignment for ${singer.name}`);
      ["left", "center", "right"].forEach((value) => align.append(new Option(value[0].toUpperCase() + value.slice(1), value)));
      align.value = singerAlignment(singer);
      align.addEventListener("change", () => { void action("update_vocalist", { id: singer.id, alignment: align.value }); });
      alignLabel.append(align);
      card.append(alignLabel);
      $("singers").append(card);
    });
    if (!state.vocalists.length) $("singers").append(el("p", "muted", "Add your first voice below."));
  }
  function renderSections() {
    if (breakHold) manualSeekUntil = 0; // rerender anchoring is not a user seek
    $("sections").replaceChildren();
    let number = 0;
    state.sections.forEach((section) => {
      const visibleLines = section.lines.filter((line) => !line.hidden);
      if (mode === "performance" && !visibleLines.length) return;
      const group = el("section", "lyric-section");
      group.classList.toggle("no-visible-lines", !visibleLines.length);
      group.dataset.sectionId = section.id;
      group.setAttribute("aria-label", section.label);
      const assignments = visibleLines.map(assignedVoices);
      const signature = (voices) => JSON.stringify(voices.map((singer) => singer.id));
      const uniform = assignments.length > 0 && assignments[0].length > 0
        && assignments.every((voices) => signature(voices) === signature(assignments[0]));
      if (uniform) {
        tintAssignment(group, assignments[0]);
      }
      const heading = el("div", "section-heading");
      let label;
      if (mode === "performance") label = el("h2", "section-label", section.label);
      else {
        label = el("input", "section-label");
        label.value = section.label;
        label.maxLength = 120;
        label.setAttribute("aria-label", `Section name: ${section.label}`);
        label.dataset.focusKey = `section-${section.id}`;
        label.addEventListener("change", () => {
          if (!label.value.trim()) label.value = section.label;
          else if (label.value.trim() !== section.label) void action("rename_section", { id: section.id, label: label.value.trim() });
        });
        label.addEventListener("keydown", (event) => { if (event.key === "Enter") label.blur(); });
      }
      const select = el("button", "text-button section-select", "Select section");
      select.type = "button";
      select.dataset.sectionId = section.id;
      select.dataset.focusKey = `select-section-${section.id}`;
      select.setAttribute("aria-label", `Select all lines in ${section.label}`);
      select.addEventListener("click", () => {
        const every = section.lines.length > 0 && section.lines.every((line) => selected.has(line.id));
        section.lines.forEach((line) => every ? selected.delete(line.id) : selected.add(line.id));
        anchor = section.lines[0]?.id || null;
        assignmentDraft = null;
        renderSelection();
      });
      select.classList.add("assignment-only");
      heading.append(label);
      if (uniform) {
        const badge = el("span", "section-voices");
        assignments[0].forEach((singer) => badge.append(voiceTag(singer)));
        heading.append(badge);
      }
      heading.append(select);
      if (mode !== "performance") {
        const addBreak = el("button", "quiet assignment-only", "+ Break");
        addBreak.dataset.addBreakSection = section.id;
        addBreak.setAttribute("aria-label", `Add vocal break to ${section.label}`);
        addBreak.addEventListener("click", () => openBreak(null, section.id, null, addBreak));
        heading.append(addBreak);
      }
      group.append(heading);
      section.lines.forEach((line) => {
        if (mode === "performance" && line.hidden) return;
        number += 1;
        const entry = el("div", `lyric-entry${line.hidden ? " is-hidden" : ""}`);
        entry.dataset.entryId = line.id;
        if (isBreak(line)) {
          entry.classList.add("break-marker");
          entry.dataset.breakId = line.id;
        }
        const row = el(mode === "performance" ? "div" : "button", "lyric-line");
        const ownVoices = !uniform || line.hidden;
        if (ownVoices) {
          row.style.setProperty("--assignment-fill", "transparent");
          tintAssignment(row, assignedVoices(line));
        }
        if (mode !== "performance") row.type = "button";
        row.dataset.lineId = line.id;
        row.dataset.focusKey = `line-${line.id}`;
        if (mode !== "performance") {
          row.setAttribute("aria-pressed", String(selected.has(line.id)));
          row.setAttribute("aria-keyshortcuts", ["Shift+ArrowDown", "Shift+ArrowUp"].join(" "));
        }
        const lineNumber = el("span", "line-number", String(number).padStart(2, "0"));
        lineNumber.setAttribute("aria-hidden", "true");
        const voices = el("span", "line-voices");
        if (ownVoices) line.vocalist_ids.forEach((id) => {
          const singer = state.vocalists.find((v) => v.id === id);
          if (!singer) return;
          voices.append(voiceTag(singer));
        });
        if (ownVoices && !voices.childNodes.length) voices.append(el("span", "unassigned-mark", "—"));
        const names = line.vocalist_ids.map((id) => state.vocalists.find((v) => v.id === id)?.name).filter(Boolean);
        row.setAttribute("aria-label", isBreak(line)
          ? `Vocal break: ${line.text}. ${line.hidden ? "Hidden. " : ""}Scroll hold; not a musical cue.`
          : `Line ${number}: ${line.text}. ${line.hidden ? "Hidden. " : ""}${names.length ? `Voices: ${names.join(", ")}` : "Unassigned"}`);
        if (mode !== "performance") {
          const mark = el("span", "selection-mark");
          mark.setAttribute("aria-hidden", "true");
          row.append(mark);
        }
        const text = el("span", "line-text", line.text || " ");
        if (isBreak(line)) text.append(el("small", "break-description", line.break_auto_resume
          ? "Scroll hold · automatic resume enabled · not a musical cue"
          : "Scroll hold · tap Continue scrolling when ready"));
        text.style.textAlign = lineAlignment(line);
        row.append(lineNumber, text);
        if (line.hidden) row.append(el("span", "hidden-label", "Hidden"));
        if (ownVoices) row.append(voices);
        if (mode !== "performance") row.addEventListener("click", (event) => selectLine(line.id, event.shiftKey));
        row.addEventListener("keydown", (event) => {
          if (event.key === "ArrowDown" || event.key === "ArrowUp") {
            event.preventDefault();
            const rows = [...document.querySelectorAll(".lyric-line")];
            const next = rows[rows.indexOf(row) + (event.key === "ArrowDown" ? 1 : -1)];
            if (next) {
              if (event.shiftKey) { if (!anchor) anchor = line.id; selectLine(next.dataset.lineId, true); }
              next.focus();
            }
          }
        });
        entry.append(row);
        if (mode !== "performance") {
          const tools = el("div", "line-tools assignment-only");
          const edit = el("button", "quiet", "Edit");
          edit.type = "button";
          edit.dataset.focusKey = `edit-line-${line.id}`;
          edit.dataset.lineEdit = line.id;
          edit.setAttribute("aria-label", `Edit line ${number}`);
          if (isBreak(line)) {
            edit.textContent = "Edit hold";
            edit.dataset.breakEdit = line.id;
          }
          edit.addEventListener("click", () => isBreak(line) ? openBreak(line.id, section.id, null, edit) : openLineEdit(line.id, edit));
          const split = el("button", "quiet", "Split");
          split.type = "button";
          split.dataset.focusKey = `split-line-${line.id}`;
          split.dataset.lineSplit = line.id;
          split.setAttribute("aria-label", `Split line ${number}`);
          split.addEventListener("click", () => openLineSplit(line.id, split));
          const visibility = el("button", "quiet", line.hidden ? "Show" : "Hide");
          visibility.type = "button";
          visibility.dataset.focusKey = `visibility-${line.id}`;
          visibility.dataset.lineVisibility = line.id;
          visibility.setAttribute("aria-label", `${line.hidden ? "Show" : "Hide"} line ${number}`);
          visibility.addEventListener("click", () => { void action("set_line_hidden", { line_ids: [line.id], hidden: !line.hidden }); });
          if (isBreak(line)) {
            const remove = el("button", "quiet", "Remove break");
            remove.dataset.breakRemove = line.id;
            remove.addEventListener("click", () => { void action("remove_break", { id: line.id }); });
            tools.append(edit, remove, visibility);
          } else {
            const addBreak = el("button", "quiet", "+ Break");
            addBreak.dataset.addBreakAfter = line.id;
            addBreak.setAttribute("aria-label", `Add vocal break after line ${number}`);
            addBreak.addEventListener("click", () => openBreak(null, section.id, line.id, addBreak));
            tools.append(edit, split, visibility, addBreak);
          }
          entry.append(tools);
        }
        group.append(entry);
      });
      $("sections").append(group);
    });
    if (!state.sections.length) $("sections").append(el("p", "empty-state", "Your next arrangement starts here. Import lyrics to create a sheet, then invite every voice in."));
  }
  function selectLine(id, range) {
    assignmentDraft = null;
    if (range && anchor) {
      const ids = allLines().map((line) => line.id);
      const from = ids.indexOf(anchor), to = ids.indexOf(id);
      if (from >= 0 && to >= 0) ids.slice(Math.min(from, to), Math.max(from, to) + 1).forEach((item) => selected.add(item));
    } else {
      selected.has(id) ? selected.delete(id) : selected.add(id);
      anchor = id;
    }
    renderSelection();
  }
  function renderSelection() {
    document.querySelectorAll("button.lyric-line").forEach((row) => row.setAttribute("aria-pressed", String(selected.has(row.dataset.lineId))));
    document.querySelectorAll(".section-select").forEach((button) => {
      const section = state.sections.find((item) => item.id === button.dataset.sectionId);
      const every = section.lines.length > 0 && section.lines.every((line) => selected.has(line.id));
      button.textContent = every ? "Deselect section" : "Select section";
      button.setAttribute("aria-pressed", String(every));
    });
    $("selected-count").textContent = selected.size ? `${selected.size} ${selected.size === 1 ? "line" : "lines"} selected` : "No lines selected";
    $("tray-count").textContent = selected.size ? `${selected.size} selected` : "No selection";
    $("selection-hint").textContent = "";
    $("chat-context").textContent = selected.size ? `${selected.size} selected ${selected.size === 1 ? "line" : "lines"}` : "Whole song context";
    $("assignment-choices").replaceChildren();
    const lines = allLines().filter((line) => selected.has(line.id));
    $("combine-preview").hidden = lines.length < 2;
    $("combine-preview").textContent = lines.length < 2 ? "" : combineSelection().valid
      ? `Combined preview: ${joinPhrases(lines.map((line) => line.text))}`
      : "To combine, select adjacent lines in one section with the same voices and hidden setting.";
    state.vocalists.forEach((singer) => {
      const label = el("label", "assignment-choice");
      const check = el("input");
      check.type = "checkbox";
      check.value = singer.id;
      check.name = "assigned-vocalist";
      check.dataset.focusKey = `assign-${singer.id}`;
      const count = lines.filter((line) => line.vocalist_ids.includes(singer.id)).length;
      check.checked = assignmentDraft ? assignmentDraft.has(singer.id) : lines.length > 0 && count === lines.length;
      check.indeterminate = !assignmentDraft && count > 0 && count < lines.length;
      const dot = el("span", "voice-dot");
      dot.style.setProperty("--voice-color", color(singer.color));
      dot.setAttribute("aria-hidden", "true");
      const status = el("span", "choice-state", check.indeterminate ? "Some" : "");
      check.addEventListener("change", () => {
        status.textContent = "";
        assignmentDraft = new Set([...document.querySelectorAll('[name="assigned-vocalist"]:checked')].map((node) => node.value));
      });
      label.append(check, dot, el("span", "choice-name", singer.name), status);
      $("assignment-choices").append(label);
    });
    if (!state.vocalists.length) $("assignment-choices").append(el("p", "muted", "Add a vocalist to start assigning voices."));
    updateControls();
    if (state) window.dispatchEvent(new CustomEvent("vocal-split-context"));
  }
  function updateControls() {
    const locked = !state || busy || chatPending;
    const selectedBreak = allLines().some((line) => selected.has(line.id) && isBreak(line));
    ["undo", "song-title", "song-artist", "new-song", "export-json", "import-json", "open-import"].forEach((id) => { $(id).disabled = locked || (id === "undo" && !state?.can_undo); });
    $("add-singer").querySelectorAll("input,button").forEach((node) => { node.disabled = locked; });
    $("singers").querySelectorAll("input,button,select").forEach((node) => { node.disabled = locked; });
    $("shared-alignment").disabled = locked;
    document.querySelectorAll(".section-label").forEach((node) => { node.disabled = locked; });
    $("assignment-options").disabled = locked || !selected.size || selectedBreak;
    ["all-singers", "no-singers", "apply-assignment", "clear-assignment"].forEach((id) => { $(id).disabled = locked || !selected.size || selectedBreak || (id !== "clear-assignment" && !state?.vocalists.length); });
    $("clear-selection").disabled = !selected.size;
    $("confirm-import").disabled = locked || previewPending || previewUnresolved;
    $("use-import-draft").hidden = !previewUnresolved || !$("import-text").value.trim();
    $("send-chat").disabled = locked || !agentReady || liveActive || accountBusy || (agentBackend === "codex" && accountUncertain);
    $("chat-message").disabled = chatPending || liveActive;
    $("microphone").disabled = liveActive || accountBusy || (agentBackend === "codex" && accountUncertain) || !recognition || (!listening && (locked || !agentReady));
    $("speak-replies").disabled = liveActive || !window.speechSynthesis;
    ["save-song", "duplicate-song", "delete-song", "auto-collapse", "mode-performance", "mode-assignment", "font-size", "scroll-speed"].forEach((id) => { $(id).disabled = locked; });
    $("merge-lines").disabled = locked || selected.size < 2 || selectedBreak;
    $("edit-line").disabled = locked || selected.size !== 1 || selectedBreak;
    $("split-line").disabled = locked || selected.size !== 1 || selectedBreak;
    $("add-break").disabled = locked || !state?.sections.length;
    $("save-break").disabled = locked;
    $("extend-break").disabled = locked || !breakHold || breakHold.seconds >= 1800;
    document.querySelectorAll("[data-add-break-section], .touch-stepper button, #speed-controls button, #font-full-range, #speed-full-range").forEach((node) => { node.disabled = locked; });
    $("save-line").disabled = locked;
    $("confirm-split").disabled = locked || !splitDraft?.offsets.length;
    $("split-position").disabled = locked || !splitDraft?.offsets.length;
    $("split-words").querySelectorAll("button").forEach((node) => { node.disabled = locked; });
    ["hide-selected", "show-selected"].forEach((id) => { $(id).disabled = locked || !selected.size; });
    document.querySelectorAll(".line-tools button, button.lyric-line, .section-select").forEach((node) => { node.disabled = locked; });
    document.querySelectorAll("[data-library-action], #create-setlist input, #create-setlist button, #rename-setlist, #delete-setlist, #finish-setlist").forEach((node) => { node.disabled = locked; });
    updateLibraryControls();
    renderNavigation();
    updateAccountControls();
  }
  function checkChoices(value) {
    assignmentDraft = new Set(value ? state.vocalists.map((singer) => singer.id) : []);
    document.querySelectorAll('[name="assigned-vocalist"]').forEach((check) => { check.checked = value; check.indeterminate = false; });
    document.querySelectorAll(".choice-state").forEach((label) => { label.textContent = ""; });
  }
  function voiceTag(singer) {
    const tag = el("span", "voice-tag");
    const dot = el("span", "voice-dot");
    dot.style.setProperty("--voice-color", color(singer.color));
    dot.setAttribute("aria-hidden", "true");
    tag.append(dot, document.createTextNode(singer.name));
    return tag;
  }
  function openDialog(id, opener = document.activeElement) {
    if (id !== "speed-dialog") pauseScroll();
    if ($(id).open) return;
    if (id === "setup-dialog") setupGeneration += 1;
    dialogOpeners.set(id, opener);
    $(id).showModal();
  }
  function applyMode(value) {
    const next = value === "assignment" ? "assignment" : "performance";
    const changed = mode !== next;
    if (changed) pauseScroll();
    mode = next;
    document.body.classList.toggle("performance", mode === "performance");
    $("mode-performance").setAttribute("aria-pressed", String(mode === "performance"));
    $("mode-assignment").setAttribute("aria-pressed", String(mode === "assignment"));
    if (changed && state) render();
  }
  function applySettings(value = {}) {
    settings.font_size = Math.max(20, Math.min(80, Number(value.font_size) || 34));
    if (!speedEditContext) applyScrollSpeed(state?.scroll_speed ?? value.scroll_speed);
    const previousAlignment = settings.shared_alignment;
    settings.shared_alignment = alignment(value.shared_alignment, "center");
    $("shared-alignment").value = settings.shared_alignment;
    $("font-size").value = settings.font_size;
    $("font-size-value").value = settings.font_size;
    $("scroll-speed").value = settings.scroll_speed;
    $("scroll-speed-value").value = settings.scroll_speed;
    syncStageControls();
    if (breakHold) manualSeekUntil = 0;
    document.documentElement.style.setProperty("--lyric-size", `${settings.font_size}px`);
    applyMode(value.mode || mode);
    if (state && previousAlignment !== settings.shared_alignment) preserveFocus(renderSections);
  }
  function applyScrollSpeed(value) {
    settings.scroll_speed = Math.max(1, Math.min(120, Number(value) || 24));
    $("scroll-speed").value = settings.scroll_speed;
    $("scroll-speed-value").value = settings.scroll_speed;
    syncStageControls();
  }
  function syncStageControls() {
    [["font", "font-size", settings.font_size, 48, 80], ["speed", "scroll-speed", settings.scroll_speed, 60, 120]].forEach(([kind, id, value, common, full]) => {
      if (value > common) $(`${kind}-full-range`).checked = true;
      $(id).max = $(`${kind}-full-range`).checked ? full : common;
      $(id).value = value;
      $(`${id}-value`).value = value;
      $(`${kind}-readout`).textContent = value;
    });
  }
  async function saveSettings(changes) {
    settingsDirty = true;
    await action("update_settings", changes);
    settingsDirty = false;
    await loadLibrary();
  }
  function pauseScroll(message = "Paused") {
    scrolling = false;
    scrollTouches.clear();
    manualScrollUntil = 0;
    manualSeekUntil = 0;
    cancelAnimationFrame(scrollFrame);
    scrollFrame = null;
    previousFrame = null;
    if (breakHold) breakHold.lastTime = null;
    $("scroll-toggle").textContent = "▶";
    $("scroll-toggle").title = "Start scrolling";
    $("scroll-toggle").setAttribute("aria-label", "Start scrolling");
    $("scroll-toggle").setAttribute("aria-pressed", "false");
    $("scroll-status").textContent = breakHold ? "Scroll hold paused. Continue scrolling when ready." : message;
    if (wakeLock) { void wakeLock.release().catch(() => {}); wakeLock = null; }
  }
  function animateScroll(time) {
    if (!scrolling || document.hidden || mode !== "performance") { pauseScroll(); return; }
    // Give manual gestures and momentum room without turning playback off.
    // Once they settle, continue from the visible position, never the old one.
    if (scrollTouches.size || performance.now() < manualScrollUntil) {
      scrollPosition = window.scrollY;
      lastWrittenScroll = window.scrollY;
      previousFrame = time;
      scrollFrame = requestAnimationFrame(animateScroll);
      return;
    }
    if (breakHold) {
      if (breakHold.auto && breakHold.lastTime !== null) {
        const elapsed = time - breakHold.lastTime;
        // Stalled/background frames cannot skip a hold or jump the sheet.
        if (elapsed > 0 && elapsed < 250) breakHold.remaining -= elapsed;
      }
      if (breakHold.auto && breakHold.remaining <= 0) clearBreakHold();
      else {
        breakHold.lastTime = time;
        previousFrame = time;
        scrollFrame = requestAnimationFrame(animateScroll);
        return;
      }
    }
    if (encounterBreak()) {
      previousFrame = time;
      scrollFrame = requestAnimationFrame(animateScroll);
      return;
    }
    if (Math.abs(window.scrollY - lastWrittenScroll) > 1) scrollPosition = window.scrollY;
    if (previousFrame !== null) {
      const elapsed = time - previousFrame;
      // A background or stalled frame must not jump the sheet forward.
      if (elapsed > 0 && elapsed < 250) {
        scrollPosition += elapsed * settings.scroll_speed / 1000;
        const end = Math.max(0, document.documentElement.scrollHeight - innerHeight);
        window.scrollTo({ top: Math.min(scrollPosition, end), behavior: "instant" });
        lastWrittenScroll = window.scrollY;
        if (scrollPosition >= end) { pauseScroll("End of song"); return; }
      }
    }
    previousFrame = time;
    scrollFrame = requestAnimationFrame(animateScroll);
  }
  function startScroll() {
    if (scrolling || mode !== "performance" || document.hidden || !state || document.querySelector("dialog[open]:not(.stage-dialog)")) return;
    if (window.scrollY >= document.documentElement.scrollHeight - innerHeight - 1) {
      pauseScroll("End of song");
      return;
    }
    scrolling = true;
    manualSeekUntil = 0;
    previousFrame = null;
    scrollPosition = window.scrollY;
    lastWrittenScroll = window.scrollY;
    $("scroll-toggle").textContent = "Ⅱ";
    $("scroll-toggle").title = "Pause scrolling";
    $("scroll-toggle").setAttribute("aria-label", "Pause scrolling");
    $("scroll-toggle").setAttribute("aria-pressed", "true");
    $("scroll-status").textContent = breakHold ? "Scroll hold · instrumental break" : "Scrolling";
    scrollFrame = requestAnimationFrame(animateScroll);
    // Optional: neither a button nor an acknowledged agent request depends on it.
    if (navigator.wakeLock) void navigator.wakeLock.request("screen").then((lock) => {
      if (!scrolling) { void lock.release(); return; }
      wakeLock = lock;
      lock.addEventListener("release", () => { if (wakeLock === lock) wakeLock = null; });
    }).catch(() => { /* autoscroll does not depend on wake lock */ });
  }
  function scrollTop() {
    pauseScroll();
    resetBreakRun();
    window.scrollTo({ top: 0, behavior: "instant" });
  }
  function clearBreakHold() {
    breakHold = null;
    $("break-hold").hidden = true;
    $("extend-break").disabled = true;
    previousFrame = null;
    scrollPosition = lastWrittenScroll = window.scrollY;
    $("scroll-status").textContent = scrolling ? "Scrolling" : "Paused";
  }
  function resetBreakRun() { clearBreakHold(); encounteredBreaks.clear(); }
  function reconcileBreakHold() {
    if (!breakHold) return;
    const line = allLines().find((item) => item.id === breakHold.id);
    if (!line || line.hidden || !isBreak(line)) { clearBreakHold(); return; }
    if (extendContext?.hold === breakHold && extendContext.songId === state.song_id
      && line.break_seconds === extendContext.target && breakHold.seconds === extendContext.from
      && Boolean(line.break_auto_resume) === breakHold.auto && line.text === breakHold.text) {
      // Defer applying the extension until the mutation itself is confirmed.
      // A conflict reload may discover a previously unconfirmed save.
      return;
    }
    if (line.break_seconds !== breakHold.seconds || Boolean(line.break_auto_resume) !== breakHold.auto || line.text !== breakHold.text) {
      pauseScroll();
      breakHold.seconds = line.break_seconds;
      breakHold.remaining = line.break_seconds * 1000;
      breakHold.auto = Boolean(line.break_auto_resume);
      breakHold.text = line.text;
      $("scroll-status").textContent = "Scroll hold edited; paused. Start scrolling to use the updated hold, or Continue scrolling to skip it.";
    }
  }
  function breakGuide() {
    const top = document.querySelector(".app-header").getBoundingClientRect().bottom;
    // Hold early, leaving the following lyrics below the marker in view.
    return { top, guide: top + Math.min(120, (innerHeight - top) * 0.22) };
  }
  function consumeManuallyPassedBreaks() {
    const { guide } = breakGuide();
    for (const marker of document.querySelectorAll(".break-marker")) {
      if (marker.getBoundingClientRect().top <= guide) encounteredBreaks.add(marker.dataset.breakId);
    }
  }
  function encounterBreak() {
    const { top, guide } = breakGuide();
    for (const marker of document.querySelectorAll(".break-marker")) {
      const id = marker.dataset.breakId;
      if (encounteredBreaks.has(id)) continue;
      const rect = marker.getBoundingClientRect();
      if (rect.bottom < top) { encounteredBreaks.add(id); continue; }
      if (rect.top > guide) break;
      const line = allLines().find((item) => item.id === id);
      if (!line || line.hidden) continue;
      encounteredBreaks.add(id);
      breakHold = { id, seconds: line.break_seconds, remaining: line.break_seconds * 1000,
        auto: Boolean(line.break_auto_resume), lastTime: null, y: window.scrollY, text: line.text };
      $("break-hold").hidden = false;
      $("extend-break").disabled = busy || chatPending || line.break_seconds >= 1800;
      $("scroll-status").textContent = "Scroll hold · instrumental break. Continue scrolling when ready.";
      return true;
    }
    return false;
  }
  function performanceState() { return { scrolling, top: Math.max(0, window.scrollY) }; }
  function commandGuard(command) {
    if (disposed || document.hidden) return "Bring this browser tab into view, then ask again.";
    if (!state || command.song_id !== state.song_id) return "The song changed. Ask again for the current song.";
    if (command.expires_at && Number(command.expires_at) <= Date.now()) return "The scroll request expired. Ask again.";
    if (!["start", "pause", "top"].includes(command.command)) return "Unsupported scroll command.";
    if (command.command === "start" && mode !== "performance") return "Switch to Performance mode, then ask to start scrolling.";
    if (command.command === "start" && document.querySelector("dialog[open]:not(#assistant-dialog)")) return "Close the open setup or editing dialog, then ask to start scrolling.";
    return "";
  }
  function observedFrame() {
    // A tab becoming hidden must not leave this poll waiting forever for RAF.
    return new Promise((resolve) => {
      let frame;
      const finish = (observed) => { cancelAnimationFrame(frame); clearTimeout(timeout); resolve(observed); };
      const timeout = setTimeout(() => finish(false), 250);
      frame = requestAnimationFrame(() => finish(true));
    });
  }
  async function executePerformance(command) {
    let detail = commandGuard(command);
    if (!detail) {
      if (command.command === "start") {
        // Explicit voice/text scroll requests may dismiss conversation only.
        // Live continues; never disturb setup/search/edit drafts.
        if ($("assistant-dialog").open) $("assistant-dialog").close();
        startScroll();
      }
      else if (command.command === "pause") pauseScroll();
      else scrollTop();
      const observed = await observedFrame();
      detail = commandGuard(command) || (!observed ? "The browser did not render the scroll operation in time. Check the sheet before asking again." : "");
      if (!observed && command.command === "start") pauseScroll();
      if (!detail && command.command === "start" && !scrolling) detail = "Scrolling did not start or was interrupted. Return above the end of the song, then ask again.";
      if (!detail && command.command === "top" && (scrolling || window.scrollY > 1)) detail = "The sheet did not stay at the top. Ask again when ready.";
      if (!detail && command.command === "pause" && scrolling) detail = "Scrolling was restarted before pause could be confirmed.";
    }
    return { client_id: browserId, id: command.id, ok: !detail,
      detail: detail || ({ start: "Scrolling started.", pause: "Scrolling paused.", top: "Returned to the top; scrolling paused." })[command.command],
      state: performanceState() };
  }
  async function pollPerformance() {
    // Independent of document/chat polling: the agent may be waiting for this ACK.
    if (disposed || performancePolling || !performanceSupported || !state) return;
    performancePolling = true;
    try {
      const query = new URLSearchParams({ client_id: browserId, song_id: state.song_id, mode, visible: String(!document.hidden) });
      const data = await api(`/api/performance?${query}`);
      for (const command of data.commands || []) {
        if (!command || typeof command.id !== "string") continue;
        let result = performanceResults.get(command.id);
        if (!result) {
          result = await executePerformance(command);
          if (disposed || document.hidden || command.song_id !== state?.song_id) {
            result = { ...result, ok: false, detail: "The song or tab visibility changed before acknowledgement.", state: performanceState() };
          }
          performanceResults.set(command.id, result);
          if (performanceResults.size > 256) performanceResults.delete(performanceResults.keys().next().value);
        }
        // A duplicate ACK describes the historical operation, not current scroll
        // position. Keep its bytes stable for the broker's idempotence check.
        await api("/api/performance/ack", { method: "POST", body: JSON.stringify(result) });
      }
      performanceError = "";
    } catch (error) {
      if (error.status === 404) { performanceSupported = false; clearInterval(performanceTimer); }
      else if (!disposed && performanceError !== error.message) {
        performanceError = error.message;
        $("scroll-status").textContent = `Agent scroll connection: ${error.message}`;
      }
    } finally { performancePolling = false; }
  }
  function currentSetlist() { return library?.setlists.find((item) => item.id === activeSetlist); }
  function currentEditingSetlist() { return library?.setlists.find((item) => item.id === editingSetlistId); }
  function showLibraryTab(tab, focus = false) {
    if (libraryTab !== tab) setupGeneration += 1;
    libraryTab = tab;
    ["songs", "setlists", "settings"].forEach((name) => {
      const chosen = name === tab;
      $(`library-tab-${name}`).setAttribute("aria-selected", String(chosen));
      $(`library-tab-${name}`).tabIndex = chosen ? 0 : -1;
      $(`library-panel-${name}`).hidden = !chosen;
    });
    if (focus) $(`library-tab-${tab}`).focus();
  }
  async function useSetlist(id) {
    const list = library?.setlists.find((item) => item.id === id);
    if (!list || busy || chatPending) return;
    const generation = setupGeneration;
    const revision = library.revision;
    if (!list.song_ids.includes(state?.song_id) && list.song_ids.length
      && !await action("open_song", { id: list.song_ids[0] }, revision)) return;
    rememberSetlist(id);
    if (generation === setupGeneration && $("setup-dialog").open) {
      $("setup-dialog").close();
      $("lyric-sheet").focus({ preventScroll: true });
    }
  }
  function rememberSetlist(id) {
    activeSetlist = id;
    try { localStorage.setItem("vocal-split-setlist", id); } catch { /* optional local preference */ }
    renderLibrary();
  }
  async function loadLibrary() {
    const sequence = ++librarySequence;
    try {
      const data = await api("/api/library");
      if (sequence !== librarySequence || disposed) return;
      if (!Array.isArray(data.songs) || !Array.isArray(data.setlists)) throw new Error("Invalid library response.");
      if (library && data.revision < library.revision) return;
      if (state && (data.revision < state.revision || data.current_song_id !== state.song_id)) return;
      library = data;
      if (activeSetlist && !currentSetlist()) activeSetlist = "";
      if (!settingsDirty) applySettings(data.settings);
      preserveFocus(renderLibrary);
      $("library-status").textContent = "Lyric edits save automatically.";
    } catch (error) {
      $("library-status").textContent = `Library unavailable: ${error.message} The current sheet is still available.`;
    }
  }
  function libraryButton(text, callback, label = text) {
    const button = el("button", "quiet", text);
    button.type = "button";
    button.dataset.libraryAction = "true";
    button.setAttribute("aria-label", label);
    button.addEventListener("click", callback);
    return button;
  }
  function renderNavigation() {
    const list = currentSetlist();
    const index = list?.song_ids.indexOf(state?.song_id) ?? -1;
    $("previous-song").disabled = !state || busy || chatPending || index <= 0;
    $("next-song").disabled = !state || busy || chatPending || index < 0 || index >= (list?.song_ids.length ?? 0) - 1;
    $("set-position").textContent = list ? `${list.name} · ${index < 0 ? "—" : index + 1}/${list.song_ids.length}` : "All songs";
    $("set-position").title = $("set-position").textContent;
  }
  function renderLibrary() {
    if (!library) return;
    $("current-song-label").textContent = `Current: ${state?.title || "Untitled song"} · ${library.songs.length} saved songs`;
    const filter = $("setlist-filter");
    filter.replaceChildren(new Option("All songs", ""));
    library.setlists.forEach((list) => filter.append(new Option(list.name, list.id)));
    filter.value = activeSetlist;
    const list = currentSetlist();
    const query = $("library-filter").value.trim().toLowerCase();
    const ordered = list ? list.song_ids.map((id) => library.songs.find((song) => song.id === id)).filter(Boolean) : library.songs;
    const songs = ordered.filter((song) => `${song.title} ${song.artist}`.toLowerCase().includes(query));
    $("song-library").replaceChildren();
    songs.forEach((song) => {
      const row = el("div", `library-song${song.id === state?.song_id ? " is-current" : ""}`);
      const text = el("div");
      text.append(el("strong", "", song.title || "Untitled song"), el("small", "", song.artist || "No artist"));
      const open = libraryButton("Open", async () => {
        const generation = setupGeneration;
        if (await action("open_song", { id: song.id }) && generation === setupGeneration && $("setup-dialog").open) {
          $("setup-dialog").close();
          $("lyric-sheet").focus({ preventScroll: true });
        }
      }, `Open ${song.title}`);
      open.dataset.focusKey = `open-song-${song.id}`;
      row.append(text, open);
      $("song-library").append(row);
    });
    if (!songs.length) $("song-library").append(el("p", "fine-print", "No songs in this view."));
    // A selected setlist shows its order; an unfiltered add menu still offers
    // every library song without switching the active setlist.
    $("setlist-overview").replaceChildren();
    library.setlists.forEach((item) => {
      const row = el("div", "setlist-overview-row");
      const buttons = el("div", "button-row");
      const use = libraryButton("Use setlist", () => { void useSetlist(item.id); }, `Use setlist ${item.name}`);
      use.dataset.useSetlist = item.id;
      const edit = libraryButton("Edit", () => {
        editingSetlistId = item.id;
        setupGeneration += 1;
        renderLibrary();
        $("setlist-rename").focus({ preventScroll: true });
      }, `Edit setlist ${item.name}`);
      edit.dataset.editSetlist = item.id;
      buttons.append(use, edit);
      row.append(el("strong", "", item.name), el("span", "fine-print", `${item.song_ids.length} songs${item.id === activeSetlist ? " · In use" : ""}`), buttons);
      $("setlist-overview").append(row);
    });
    if (!library.setlists.length) $("setlist-overview").append(el("p", "fine-print", "No setlists yet. Create one below."));
    const editList = currentEditingSetlist();
    $("setlist-editor").hidden = !editList;
    $("setlist-songs").replaceChildren();
    if (editList) {
      const list = editList;
      $("setlist-rename").value = setlistRenameDrafts.get(list.id) ?? list.name;
      list.song_ids.forEach((id, index) => {
        const song = library.songs.find((item) => item.id === id);
        const row = el("div", "setlist-song");
        const up = libraryButton("↑", () => moveSetlistSong(index, -1), `Move ${song?.title || "song"} up`);
        const down = libraryButton("↓", () => moveSetlistSong(index, 1), `Move ${song?.title || "song"} down`);
        up.disabled = index === 0; down.disabled = index === list.song_ids.length - 1;
        up.dataset.edgeDisabled = String(index === 0);
        down.dataset.edgeDisabled = String(index === list.song_ids.length - 1);
        row.append(el("span", "", `${index + 1}. ${song?.title || "Missing song"}`), up, down,
          libraryButton("×", () => { void action("update_setlist", { id: list.id, song_ids: list.song_ids.filter((item) => item !== id) }); }, `Remove ${song?.title || "song"} from setlist`));
        $("setlist-songs").append(row);
      });
      const addLabel = el("label", "", "Add a song to this setlist");
      const add = el("select"); add.id = "setlist-add-song"; add.setAttribute("aria-label", "Add a song to this setlist"); add.dataset.libraryAction = "true";
      add.append(new Option("Choose a song…", ""));
      library.songs.filter((song) => !list.song_ids.includes(song.id)).forEach((song) => add.append(new Option(song.title || "Untitled song", song.id)));
      add.addEventListener("change", () => { if (add.value) void action("update_setlist", { id: list.id, song_ids: [...list.song_ids, add.value] }); });
      addLabel.append(add); $("setlist-songs").append(addLabel);
    }
    renderNavigation();
    updateLibraryControls();
  }
  function updateLibraryControls() {
    document.querySelectorAll("[data-library-action]").forEach((node) => { node.disabled = !state || busy || chatPending || node.dataset.edgeDisabled === "true"; });
  }
  function moveSetlistSong(index, delta) {
    const list = currentEditingSetlist();
    if (!list || index + delta < 0 || index + delta >= list.song_ids.length) return;
    const ids = [...list.song_ids];
    [ids[index], ids[index + delta]] = [ids[index + delta], ids[index]];
    void action("update_setlist", { id: list.id, song_ids: ids });
  }
  function renderCollapseScope() {
    const value = $("collapse-scope").value;
    $("collapse-scope").replaceChildren(new Option("Entire song", ""));
    state.sections.forEach((section) => $("collapse-scope").append(new Option(section.label, section.id)));
    if ([...$("collapse-scope").options].some((item) => item.value === value)) $("collapse-scope").value = value;
  }
  function joinPhrases(phrases) {
    return phrases.reduce((result, phrase, index) => !index ? phrase.trim()
      : result + (/[,.;:!?…]["'’”)]*$/.test(result) ? " " : ", ") + phrase.trim(), "");
  }
  function combineSelection() {
    const sections = state.sections.filter((section) => section.lines.some((line) => selected.has(line.id)));
    const lines = sections[0]?.lines || [];
    const indices = lines.flatMap((line, index) => selected.has(line.id) ? [index] : []);
    const chosen = lines.filter((line) => selected.has(line.id));
    const signature = (line) => [...line.vocalist_ids].sort().join("\u0000");
    return { chosen, valid: sections.length === 1 && chosen.length >= 2 && indices.at(-1) - indices[0] + 1 === chosen.length
      && chosen.every((line) => !isBreak(line) && signature(line) === signature(chosen[0]) && Boolean(line.hidden) === Boolean(chosen[0].hidden)) };
  }
  function mergeSelection() {
    const { chosen, valid } = combineSelection();
    if (!valid) {
      notify("Choose adjacent lines in one section with the same voices and hidden setting. Assign the same voices first if needed, then combine. Section breaks are kept.", true);
      return;
    }
    void action("merge_lines", { line_ids: chosen.map((line) => line.id) });
  }
  function isEditing() {
    const active = document.activeElement;
    return $("import-dialog").open || $("edit-dialog").open || $("break-dialog").open || (active && active.matches("input:not([type='checkbox']),textarea"))
      || Boolean(window.getSelection()?.toString());
  }
  async function poll() {
    if (polling || busy || chatPending || listening || disposed || document.hidden) return;
    polling = true;
    try {
      const data = await api("/api/state");
      if (!disposed && !busy && !chatPending && !isEditing() && (!state || data.revision !== state.revision)) {
        acceptState(data);
        saved("All changes saved");
      }
      if (connectionInterrupted) { saved("Reconnected"); connectionInterrupted = false; }
      if (++statusTicks % 5 === 0) { await loadStatus(); await loadLibrary(); }
    } catch { connectionInterrupted = true; saved("Connection interrupted"); }
    finally { polling = false; }
  }
  async function loadStatus() {
    try {
      const status = await api("/api/status");
      const agent = status.agent || {};
      agentBackend = agent.backend || "constellation";
      agentReady = agentBackend === "codex" ? agent.chat_available === true && Boolean(agent.signed_in) && !accountUncertain : typeof agent.available === "boolean" ? agent.available : Boolean(agent.configured);
      $("chatgpt-account").hidden = agentBackend !== "codex";
      $("assistant-heading").textContent = agentBackend === "codex" ? "Rehearsal partner · ChatGPT" : "Constellation";
      $("agent-status").textContent = agent.detail || (agentReady ? "Agent connected to this arrangement." : "Agent unavailable. You can still arrange lyrics manually.");
    } catch { agentReady = false; $("agent-status").textContent = "Agent status unavailable. Manual editing still works."; }
    updateControls();
  }
  function updateAccountControls() {
    const locked = accountBusy || accountPolling || chatPending || liveActive;
    const pending = account?.login?.status === "pending";
    $("chatgpt-login").disabled = locked || accountUncertain || pending || Boolean(account?.signed_in);
    $("chatgpt-device").disabled = locked || accountUncertain || pending || Boolean(account?.signed_in);
    $("chatgpt-refresh").disabled = locked || accountPolling;
    $("chatgpt-cancel").hidden = !pending;
    $("chatgpt-cancel").disabled = locked || accountUncertain;
    $("chatgpt-logout").hidden = !account?.signed_in;
    $("chatgpt-logout").disabled = locked || accountUncertain;
    $("chatgpt-alternative").hidden = Boolean(account?.signed_in) || pending;
  }
  function stopSpeechForAccount() {
    if (recognition && listening) {
      speechFailed = true;
      recognition.abort();
    }
  }
  async function accountApi(path, body) {
    const controller = new AbortController();
    // A cold official runtime needs initialization followed by an account RPC.
    // Leave room for both bounded operations and cleanup, not just one RPC.
    const timer = setTimeout(() => controller.abort(), 130000);
    try {
      return await api(path, { signal: controller.signal, ...(body ? { method: "POST", body: JSON.stringify(body) } : {}) });
    } finally { clearTimeout(timer); }
  }
  function clearAccountLink() {
    $("chatgpt-auth-link").hidden = true;
    $("chatgpt-auth-link").removeAttribute("href");
    $("chatgpt-code").hidden = true;
    $("chatgpt-code").textContent = "";
    $("chatgpt-device-help").hidden = true;
    $("chatgpt-pending").hidden = true;
  }
  function renderAccount(value) {
    const wasSignedIn = Boolean(account?.signed_in);
    account = value;
    const loginStatus = value.login?.status || "idle";
    accountUncertain = loginStatus === "unknown";
    agentReady = !accountUncertain && value.chat_available === true && Boolean(value.signed_in);
    if (!agentReady) stopSpeechForAccount();
    const pending = loginStatus === "pending";
    clearAccountLink();
    if (pending) {
      try {
        const url = new URL(value.login.auth_url);
        if (typeof value.login.auth_url !== "string" || value.login.auth_url.length > 16000
          || /[\s\\\u0000-\u001f\u007f-\uffff]/.test(value.login.auth_url)
          || url.protocol !== "https:" || !["auth.openai.com", "chatgpt.com"].includes(url.hostname)
          || url.username || url.password || url.hash || (url.port && url.port !== "443")) throw new Error("Untrusted sign-in URL");
        $("chatgpt-auth-link").href = url.href;
        $("chatgpt-auth-link").textContent = value.login.browser_opened === true ? "Reopen sign-in page ↗" : "Open sign-in page ↗";
        $("chatgpt-auth-link").hidden = false;
        $("chatgpt-pending").hidden = false;
        if (value.login.method === "device" && typeof value.login.user_code === "string") {
          $("chatgpt-code").textContent = value.login.user_code.slice(0, 40);
          $("chatgpt-code").hidden = false;
          $("chatgpt-device-help").hidden = false;
        }
      } catch {
        $("account-status").textContent = "The runtime did not return a supported OpenAI sign-in link. Cancel this sign-in before trying again.";
        updateControls();
        return;
      }
    }
    const signedIn = value.signed_in ? `Signed in with ChatGPT${value.plan ? ` (${String(value.plan).slice(0, 40)})` : ""}. ${agentReady ? "Ready for your next message." : "Agent chat is disabled in this build. Manual arranging still works."}` : "";
    const terminal = {
      failed: "ChatGPT sign-in did not complete. You can try again or use a code instead.",
      cancelled: "Sign-in cancelled. You can sign in again when ready.",
      unknown: "Sign-in could not be confirmed. Use Check sign-in before starting another attempt.",
    };
    const waiting = value.login?.browser_open_status === "unknown"
      ? "Browser opening was not confirmed; it may still open later. Use the sign-in link below if needed. Keep the Vocal Split launcher open."
      : value.login?.method === "device"
      ? "Enter the code on OpenAI’s page, then return here. Keep the Vocal Split launcher open."
      : value.login?.browser_opened === true
        ? "Finish sign-in in the browser that opened, then return here. Keep the Vocal Split launcher open."
        : "Open the sign-in page below to continue. Keep the Vocal Split launcher open.";
    $("account-status").textContent = pending ? waiting : terminal[loginStatus] || signedIn
      || (wasSignedIn ? "Signed out. Manual arranging is ready." : "Not signed in. Sign-in is optional for manual arranging.");
    $("agent-status").textContent = agentReady ? "ChatGPT connected." : "Manual arranging is ready. ChatGPT agent chat is disabled in this build.";
    updateControls();
    scheduleAccountPoll();
  }
  function scheduleAccountPoll() {
    clearTimeout(accountTimer);
    if (disposed || !$("assistant-dialog").open || account?.login?.status !== "pending") return;
    accountTimer = setTimeout(() => { void loadAccount(); }, 2000);
  }
  async function loadAccount() {
    if (agentBackend !== "codex" || accountBusy || accountPolling || disposed) return;
    const generation = accountGeneration;
    accountPolling = true;
    updateAccountControls();
    try {
      const value = await accountApi("/api/agent/account");
      if (!disposed && generation === accountGeneration) renderAccount(value);
    } catch {
      if (!disposed && generation === accountGeneration) {
        accountUncertain = true;
        agentReady = false;
        stopSpeechForAccount();
        clearAccountLink();
        $("account-status").textContent = "Sign-in status could not be confirmed. Nothing was retried. Use Check sign-in to reconcile before starting another login.";
        clearTimeout(accountTimer);
      }
    } finally { accountPolling = false; updateControls(); }
  }
  async function accountAction(path, body) {
    if (accountBusy || accountUncertain || chatPending || liveActive || accountPolling) return;
    stopSpeechForAccount();
    accountBusy = true;
    accountGeneration += 1;
    clearTimeout(accountTimer);
    clearAccountLink();
    $("account-status").textContent = "Contacting the local sign-in runtime…";
    updateControls();
    try {
      renderAccount(await accountApi(path, body));
    } catch (error) {
      accountUncertain = true;
      agentReady = false;
      $("account-status").textContent = `The sign-in action could not be confirmed. ${error.message} Nothing was retried. Use Check sign-in before continuing.`;
    } finally { accountBusy = false; updateControls(); }
  }
  function chatBubble(role, text) {
    const message = el("div", `chat-message ${role}`);
    message.append(el("span", "message-label", role === "user" ? "YOU" : agentBackend === "codex" ? "CHATGPT · CODEX" : "CONSTELLATION"), el("p", "", text));
    $("chat-log").append(message);
    $("chat-log").scrollTop = $("chat-log").scrollHeight;
    return message;
  }
  async function sendChat(message) {
    if (!message.trim() || !state || busy || chatPending || accountBusy || (agentBackend === "codex" && accountUncertain) || !agentReady || liveActive) return false;
    const focus = captureFocus();
    if (listening) { speechFailed = true; recognition.abort(); }
    chatPending = true;
    updateControls();
    chatBubble("user", message.trim());
    const waiting = chatBubble("assistant", "Working on your arrangement…");
    saved("Agent working…");
    try {
      const result = await api("/api/chat", { method: "POST", body: JSON.stringify({ message: message.trim(), browser_id: browserId, selected_line_ids: [...selected], song_id: state.song_id, expected_revision: state.revision }) });
      acceptState(result.state);
      await loadLibrary();
      waiting.remove();
      chatBubble("assistant", String(result.reply || "The arrangement is updated."));
      saved("All changes saved");
      if (!liveActive && $("speak-replies").checked && result.reply && window.speechSynthesis) {
        try {
          window.speechSynthesis.cancel();
          window.speechSynthesis.speak(new SpeechSynthesisUtterance(String(result.reply)));
        } catch { $("voice-status").textContent = "The reply is ready, but browser audio could not start. Read the reply above."; }
      }
      return true;
    } catch (error) {
      waiting.remove();
      chatBubble("assistant", `I could not confirm that request. ${error.message} Check the sheet before sending it again.`);
      await conflict(error);
      return false;
    } finally { chatPending = false; updateControls(); restoreFocus(focus, true); }
  }
  function retainSpeech(text) {
    const draft = $("chat-message").value.trim();
    $("chat-message").value = draft ? `${draft}\n${text}` : text;
    $("voice-status").textContent = "Microphone off. Speech was added to your message draft. Review the song and selection before sending.";
  }
  function configureSpeech() {
    const SpeechRecognition = window.SpeechRecognition || window.webkitSpeechRecognition;
    if (SpeechRecognition) {
      recognition = new SpeechRecognition();
      recognition.lang = document.documentElement.lang || "en-US";
      recognition.continuous = false;
      recognition.interimResults = true;
      recognition.onstart = () => {
        listening = true;
        $("microphone").setAttribute("aria-pressed", "true");
        $("microphone").textContent = "Stop & send";
        $("voice-status").textContent = "Listening. Choose Stop & send when finished. Final speech is sent to your rehearsal partner.";
        updateControls();
      };
      recognition.onresult = (event) => {
        let interim = "";
        for (let index = event.resultIndex; index < event.results.length; index += 1) {
          if (event.results[index].isFinal) finalSpeech += `${event.results[index][0].transcript} `;
          else interim += event.results[index][0].transcript;
        }
        $("voice-status").textContent = `Heard: ${finalSpeech}${interim}`;
      };
      recognition.onerror = (event) => {
        speechFailed = true;
        const explanations = { "not-allowed": "Microphone permission was denied. You can type instead.", "audio-capture": "No microphone is available. You can type instead.", "no-speech": "No speech was detected. Choose Talk to try again.", "network": "The browser speech service could not connect. You can type instead.", "aborted": "Microphone stopped." };
        $("voice-status").textContent = explanations[event.error] || `Speech input stopped (${event.error}). You can type instead.`;
      };
      recognition.onend = () => {
        listening = false;
        $("microphone").setAttribute("aria-pressed", "false");
        $("microphone").textContent = "Talk";
        updateControls();
        const text = finalSpeech.trim();
        finalSpeech = "";
        if (!speechFailed && text && !disposed) {
          if (!speechContext || state.revision !== speechContext.revision || JSON.stringify([...selected]) !== speechContext.selection) {
            retainSpeech(text);
            return;
          }
          $("voice-status").textContent = "Microphone off. Sending finalized speech…";
          void sendChat(text).then((sent) => {
            if (sent) $("voice-status").textContent = "Microphone off. Choose Talk for another message.";
            else retainSpeech(text);
          });
        } else if (!speechFailed) $("voice-status").textContent = "Microphone off. No finalized speech to send.";
      };
    } else $("voice-status").textContent = "Speech input is not supported in this browser. Type a message instead.";
    if (!window.speechSynthesis) {
      $("speak-replies").disabled = true;
      $("stop-speaking").disabled = true;
    }
    updateControls();
  }

  ["setup-dialog", "assistant-dialog", "search-dialog", "import-dialog", "edit-dialog", "split-dialog"].forEach((id) => {
    const dialog = $(id);
    dialog.addEventListener("click", (event) => {
      if (event.target !== dialog) return;
      const box = dialog.getBoundingClientRect();
      if (event.clientX < box.left || event.clientX > box.right || event.clientY < box.top || event.clientY > box.bottom) dialog.close();
    });
    dialog.addEventListener("close", () => {
      const original = dialogOpeners.get(id);
      const opener = original?.isConnected ? original : [...document.querySelectorAll("[data-focus-key]")].find((node) => original?.dataset.focusKey && node.dataset.focusKey === original.dataset.focusKey);
      const topDialog = [...document.querySelectorAll("dialog[open]")].at(-1);
      if (opener?.isConnected && (!topDialog || topDialog.contains(opener))
        && (!opener.closest("dialog") || opener.closest("dialog").open)) opener.focus({ preventScroll: true });
      if (id === "setup-dialog") { setupGeneration += 1; $("open-setup").setAttribute("aria-expanded", "false"); }
      if (id === "assistant-dialog") $("open-assistant").setAttribute("aria-expanded", "false");
      if (id === "search-dialog") {
        document.querySelectorAll("[data-open-search]").forEach((button) => button.setAttribute("aria-expanded", "false"));
        searchSequence += 1;
        if ($("search-submit").disabled) $("search-status").textContent = "Search paused. Your query is kept; choose Search to try again.";
        $("search-submit").disabled = false;
      }
    });
  });
  document.querySelectorAll("[data-close]").forEach((button) => button.addEventListener("click", () => $(button.dataset.close).close()));
  $("open-setup").addEventListener("click", () => { openDialog("setup-dialog"); $("open-setup").setAttribute("aria-expanded", "true"); void loadLibrary(); });
  $("open-assistant").addEventListener("click", () => {
    openDialog("assistant-dialog");
    $("open-assistant").setAttribute("aria-expanded", "true");
    void loadStatus().then(() => loadAccount());
  });
  $("chatgpt-login").addEventListener("click", () => { void accountAction("/api/agent/login", { method: "browser" }); });
  $("chatgpt-device").addEventListener("click", () => { void accountAction("/api/agent/login", { method: "device" }); });
  $("chatgpt-cancel").addEventListener("click", () => { void accountAction("/api/agent/login/cancel", {}); });
  $("chatgpt-logout").addEventListener("click", () => { void accountAction("/api/agent/logout", {}); });
  $("chatgpt-refresh").addEventListener("click", () => { void loadAccount(); });
  $("assistant-dialog").addEventListener("close", () => { clearTimeout(accountTimer); });
  document.querySelectorAll("[data-open-search]").forEach((button) => button.addEventListener("click", () => {
    openDialog("search-dialog", button);
    button.setAttribute("aria-expanded", "true");
    $("lyrics-search").focus();
  }));
  ["performance", "assignment"].forEach((value) => $(`mode-${value}`).addEventListener("click", () => {
    applyMode(value);
    void saveSettings({ mode: value });
  }));
  $("scroll-toggle").addEventListener("click", () => { if (scrolling) pauseScroll(); else startScroll(); });
  $("scroll-top").addEventListener("click", scrollTop);
  $("continue-scroll").addEventListener("click", () => { clearBreakHold(); if (!scrolling) startScroll(); });
  $("extend-break").addEventListener("click", async () => {
    if (!breakHold || busy || chatPending || breakHold.seconds >= 1800) return;
    const hold = breakHold, songId = state.song_id, revision = state.revision;
    const target = Math.min(1800, hold.seconds + 10);
    extendContext = { hold, songId, from: hold.seconds, target };
    try {
      const ok = await action("update_break", { id: hold.id, seconds: target }, revision);
      if (ok && breakHold === hold && state.song_id === songId) {
        hold.remaining += (target - hold.seconds) * 1000;
        hold.seconds = target;
        $("scroll-status").textContent = "Scroll hold extended.";
        notify("Scroll hold extended.");
      }
    } finally { extendContext = null; reconcileBreakHold(); updateControls(); }
  });
  [["font", "font-size", 2], ["speed", "scroll-speed", 1]].forEach(([kind, id, step]) => {
    $(`${kind}-full-range`).addEventListener("change", () => {
      if (!$(`${kind}-full-range`).checked && settings[id.replace("-", "_")] > (kind === "font" ? 48 : 60)) {
        $(`${kind}-full-range`).checked = true;
        notify("Your saved higher value is kept. Lower it before switching to the common range.");
      }
      syncStageControls();
    });
    [["decrease", -step], ["increase", step]].forEach(([direction, delta]) => {
      $(`${kind}-${direction}`).addEventListener("click", () => {
        if (busy || chatPending || !state) return;
        $(id).value = Math.max(Number($(id).min), Math.min(Number($(id).max), Number($(id).value) + delta));
        $(id).dispatchEvent(new Event("input", { bubbles: true }));
        $(id).dispatchEvent(new Event("change", { bubbles: true }));
      });
    });
  });
  $("speed-control").addEventListener("click", (event) => {
    openDialog("speed-dialog", event.currentTarget);
    $("speed-control").setAttribute("aria-expanded", "true");
  });
  $("speed-dialog").addEventListener("close", () => {
    $("speed-control").setAttribute("aria-expanded", "false");
    if ($("speed-inline-host").contains($("speed-controls"))) $("scroll-speed").focus({ preventScroll: true });
    else if ($("speed-control").getClientRects().length) $("speed-control").focus({ preventScroll: true });
  });
  $("shared-alignment").addEventListener("change", () => { void saveSettings({ shared_alignment: $("shared-alignment").value }); });
  ["font-size", "scroll-speed"].forEach((id) => {
    const key = id.replace("-", "_");
    $(id).addEventListener("input", () => {
      if (id === "scroll-speed" && !speedEditContext) speedEditContext = { songId: state?.song_id, revision: state?.revision };
      settings[key] = Number($(id).value);
      $(`${id}-value`).value = $(id).value;
      syncStageControls();
      if (id === "font-size") {
        if (breakHold) manualSeekUntil = 0;
        document.documentElement.style.setProperty("--lyric-size", `${settings.font_size}px`);
      }
    });
    $(id).addEventListener("change", async () => {
      if (id !== "scroll-speed") { void saveSettings({ [key]: settings[key] }); return; }
      const context = speedEditContext || { songId: state?.song_id, revision: state?.revision };
      const speed = settings.scroll_speed;
      speedEditContext = null;
      if (!state || context.songId !== state.song_id) {
        if (state) applyScrollSpeed(state.scroll_speed);
        notify("The song changed. Adjust the speed for the currently open song.", true);
        return;
      }
      settingsDirty = true;
      try { await action("update_settings", { scroll_speed: speed }, context.revision); }
      finally { settingsDirty = false; applyScrollSpeed(state?.scroll_speed ?? library?.settings.scroll_speed); await loadLibrary(); }
    });
  });
  function manualScroll() { if (scrolling) manualScrollUntil = performance.now() + 140; }
  function armManualSeek() {
    // A scroll event alone is not user intent: font changes and document
    // rerenders can make the browser anchor the same visible line at a new Y.
    manualSeekUntil = performance.now() + 600;
    manualScroll();
  }
  function outsideSheet(event) { return event.target.closest(".app-header,.break-hold,dialog"); }
  document.addEventListener("wheel", (event) => {
    // Wheel input over pinned stage controls still scrolls the document.
    if (event.isTrusted && !event.target.closest("dialog")) armManualSeek();
  }, { passive: true });
  document.addEventListener("pointerdown", (event) => {
    if (event.isTrusted && !outsideSheet(event)) armManualSeek();
  }, { passive: true });
  document.addEventListener("touchstart", (event) => {
    if (!event.isTrusted || outsideSheet(event)) return;
    for (const touch of event.changedTouches || []) scrollTouches.add(touch.identifier);
    armManualSeek();
  }, { passive: true });
  ["touchend", "touchcancel"].forEach((type) => document.addEventListener(type, (event) => {
    const tracked = [...event.changedTouches || []].some((touch) => scrollTouches.has(touch.identifier));
    for (const touch of event.changedTouches || []) scrollTouches.delete(touch.identifier);
    if (tracked) armManualSeek();
  }, { passive: true }));
  window.addEventListener("scroll", () => {
    if (Math.abs(window.scrollY - lastWrittenScroll) <= 1) return;
    const seeking = scrollTouches.size || performance.now() < manualSeekUntil;
    if (seeking) {
      // A manual crossing chooses a new reading position, even if the marker
      // remains visible above the guide. Do not hold retroactively afterward.
      consumeManuallyPassedBreaks();
      if (breakHold && Math.abs(window.scrollY - breakHold.y) > 24) clearBreakHold();
      manualSeekUntil = performance.now() + 600; // include touch/wheel momentum
    } else if (breakHold) {
      // Layout anchoring keeps the hold and its exact remaining/manual state.
      breakHold.y = window.scrollY;
    }
    manualScroll();
  }, { passive: true });
  document.addEventListener("keydown", (event) => {
    if (event.isTrusted && ["ArrowDown", "ArrowUp", "PageDown", "PageUp", "Home", "End", " "].includes(event.key)
      && !event.target.closest("dialog")
      && !event.target.matches("input,textarea,select")
      && !(event.key === " " && event.target.closest("button,summary"))) armManualSeek();
  });
  window.addEventListener("resize", () => {
    // Browser chrome may resize the viewport during an iPad swipe. Keep
    // playback on and rebase to the visible sheet instead of stopping it.
    if (scrolling) {
      scrollPosition = lastWrittenScroll = window.scrollY;
      previousFrame = null;
      manualScroll();
    }
  });
  $("library-filter").addEventListener("input", renderLibrary);
  ["songs", "setlists", "settings"].forEach((tab, index, tabs) => {
    $(`library-tab-${tab}`).addEventListener("click", () => showLibraryTab(tab));
    $(`library-tab-${tab}`).addEventListener("keydown", (event) => {
      if (!["ArrowRight", "ArrowLeft", "Home", "End"].includes(event.key)) return;
      event.preventDefault();
      const next = event.key === "Home" ? 0 : event.key === "End" ? 2 : (index + (event.key === "ArrowRight" ? 1 : 2)) % 3;
      showLibraryTab(tabs[next], true);
    });
  });
  $("setlist-filter").addEventListener("change", () => rememberSetlist($("setlist-filter").value));
  $("save-song").addEventListener("click", () => { void action("save_song"); });
  $("duplicate-song").addEventListener("click", () => { void action("duplicate_song"); });
  $("delete-song").addEventListener("click", () => {
    if (window.confirm(`Delete “${state?.title || "Untitled song"}” from the library and all setlists?`)) void action("delete_song", { id: state.song_id });
  });
  $("create-setlist").addEventListener("submit", async (event) => {
    event.preventDefault();
    const name = $("setlist-name").value.trim();
    if (name && await action("create_setlist", { name, song_ids: [] })) {
      $("setlist-name").value = "";
      const created = library?.setlists.filter((item) => item.name === name).at(-1);
      if (created) { editingSetlistId = created.id; setupGeneration += 1; renderLibrary(); }
    }
  });
  $("setlist-rename").addEventListener("input", () => { if (editingSetlistId) setlistRenameDrafts.set(editingSetlistId, $("setlist-rename").value); });
  async function finishSetlist() {
    if (busy || chatPending || !$("setup-dialog").open) return;
    const list = currentEditingSetlist(), draft = $("setlist-rename").value;
    const name = draft.trim(), generation = setupGeneration;
    if (!list) return;
    if (!name) { notify("A setlist needs a name.", true); $("setlist-rename").focus(); return; }
    // An explicit draft still needs confirmation even if it matches our cached
    // name: a previous save may have committed before its response was lost.
    if ((name !== list.name || setlistRenameDrafts.has(list.id))
      && !await action("update_setlist", { id: list.id, name })) {
      $("library-status").textContent = "Save was not confirmed. Your name draft is kept. Check the setlist before trying again.";
      return;
    }
    // A delayed save must not dismiss a newer editing session or newer typing.
    if (generation === setupGeneration && $("setup-dialog").open && editingSetlistId === list.id
      && $("setlist-rename").value === draft) {
      setlistRenameDrafts.delete(list.id);
      rememberSetlist(list.id);
      renderLibrary();
      $("setup-dialog").close();
    }
  }
  $("rename-setlist").addEventListener("click", () => { void finishSetlist(); });
  $("finish-setlist").addEventListener("click", () => { void finishSetlist(); });
  $("delete-setlist").addEventListener("click", () => {
    const list = currentEditingSetlist();
    if (list && window.confirm(`Delete setlist “${list.name}”? The songs stay in your library.`)) void action("delete_setlist", { id: list.id });
  });
  [["previous-song", -1], ["next-song", 1]].forEach(([id, delta]) => $(id).addEventListener("click", () => {
    const list = currentSetlist(), index = list?.song_ids.indexOf(state?.song_id) ?? -1;
    if (list && index >= 0 && list.song_ids[index + delta]) void action("open_song", { id: list.song_ids[index + delta] });
  }));
  $("max-chars").addEventListener("input", () => { $("max-chars-value").value = $("max-chars").value; });
  $("merge-lines").addEventListener("click", mergeSelection);
  $("auto-collapse").addEventListener("click", () => {
    const args = { max_chars: Number($("max-chars").value) };
    if ($("collapse-scope").value) args.section_id = $("collapse-scope").value;
    void action("auto_collapse", args);
  });
  function openBreak(id, sectionId, afterId, opener) {
    if (!state || busy || chatPending) return;
    const line = allLines().find((item) => item.id === id);
    breakDraft = { id, sectionId, afterId, songId: state.song_id, revision: state.revision };
    breakDraftGeneration += 1;
    $("break-heading").textContent = id ? "Edit vocal break" : "Add vocal break";
    $("break-label").value = line?.text || "Instrumental break";
    $("break-seconds").value = line?.break_seconds || 30;
    $("break-auto-resume").checked = Boolean(line?.break_auto_resume);
    $("break-section").replaceChildren(...state.sections.map((section) => new Option(section.label, section.id)));
    $("break-section").value = sectionId;
    $("break-location").hidden = Boolean(id);
    $("break-placement").value = afterId ? "after" : "end";
    $("break-status").textContent = "Nothing changes until you save.";
    updateBreakPlacement();
    openDialog("break-dialog", opener);
  }
  function updateBreakPlacement() {
    const hasAnchor = breakDraft?.afterId && $("break-section").value === breakDraft.sectionId;
    [...$("break-placement").options].forEach((option) => { option.disabled = option.value !== "end" && !hasAnchor; });
    if (!hasAnchor) $("break-placement").value = "end";
  }
  $("add-break").addEventListener("click", (event) => {
    const lineId = [...selected].at(-1);
    const section = state.sections.find((item) => item.lines.some((line) => line.id === lineId)) || state.sections[0];
    if (section) openBreak(null, section.id, lineId || null, event.currentTarget);
  });
  $("break-section").addEventListener("change", updateBreakPlacement);
  ["break-label", "break-seconds", "break-auto-resume", "break-section", "break-placement"].forEach((id) => {
    $(id).addEventListener("input", () => { breakDraftGeneration += 1; });
  });
  function setBreakSeconds(value) {
    $("break-seconds").value = Math.max(1, Math.min(1800, value));
    breakDraftGeneration += 1;
  }
  $("break-less").addEventListener("click", () => setBreakSeconds(Number($("break-seconds").value) - 5));
  $("break-more").addEventListener("click", () => setBreakSeconds(Number($("break-seconds").value) + 5));
  document.querySelectorAll("[data-break-preset]").forEach((button) => button.addEventListener("click", () => setBreakSeconds(Number(button.dataset.breakPreset))));
  $("break-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    if (!breakDraft || busy || chatPending) return;
    const draft = breakDraft, generation = breakDraftGeneration;
    if (draft.songId !== state.song_id || draft.revision !== state.revision) {
      $("break-status").textContent = "The sheet changed. Your draft is kept. Cancel and reopen the intended break before saving.";
      return;
    }
    const args = { seconds: Number($("break-seconds").value), text: $("break-label").value.trim() || "Instrumental break",
      auto_resume: $("break-auto-resume").checked };
    if (!Number.isInteger(args.seconds) || args.seconds < 1 || args.seconds > 1800) return;
    if (draft.id) args.id = draft.id;
    else {
      args.section_id = $("break-section").value;
      if ($("break-placement").value !== "end" && args.section_id === draft.sectionId && draft.afterId) {
        args[$("break-placement").value === "before" ? "before_line_id" : "after_line_id"] = draft.afterId;
      }
    }
    const ok = await action(draft.id ? "update_break" : "insert_break", args, draft.revision);
    if (draft !== breakDraft || generation !== breakDraftGeneration || !$("break-dialog").open) {
      if (ok) notify("The submitted break was saved. Your newer draft is kept.");
      return;
    }
    if (ok) $("break-dialog").close();
    else $("break-status").textContent = "Save was not confirmed. Your draft is kept. Check the sheet before trying again.";
  });
  function openLineEdit(id, opener) {
    if (busy || chatPending || !allLines().some((line) => line.id === id && !isBreak(line))) return;
    editLineId = id;
    editDraftGeneration += 1;
    editContext = { songId: state.song_id, revision: state.revision };
    $("edit-text").value = allLines().find((line) => line.id === editLineId)?.text || "";
    $("edit-status").textContent = "Keeps this line’s ID, voice assignments and hidden setting.";
    openDialog("edit-dialog", opener);
    // Keep focus in the initiating touch gesture so iPad's keyboard can open.
    $("edit-text").focus();
  }
  $("edit-line").addEventListener("click", (event) => {
    if (selected.size === 1) openLineEdit([...selected][0], event.currentTarget);
  });
  [["hide-selected", true], ["show-selected", false]].forEach(([id, hidden]) => $(id).addEventListener("click", () => {
    if (selected.size) void action("set_line_hidden", { line_ids: [...selected], hidden });
  }));
  $("edit-line-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    const text = $("edit-text").value.trim();
    const generation = editDraftGeneration;
    if (!editContext || state.song_id !== editContext.songId || state.revision !== editContext.revision) {
      $("edit-status").textContent = "The sheet changed while you were editing. Your draft is kept. Copy your text, then cancel and reopen the intended line before saving.";
      return;
    }
    const ok = text && await action("update_line", { id: editLineId, text }, editContext.revision);
    if (generation !== editDraftGeneration) {
      $("edit-status").textContent = ok ? "Your submitted text was saved. Your newer draft is kept; cancel and reopen the line before saving it." : "Save was not confirmed. Your newer draft is kept.";
      return;
    }
    if (ok) $("edit-dialog").close();
    else $("edit-status").textContent = "Save was not confirmed. Your draft is kept. Check the latest sheet before trying again.";
  });
  $("edit-text").addEventListener("input", () => { editDraftGeneration += 1; });

  function splitOffsets(text) {
    const points = Array.from(text);
    let boundaries;
    if (typeof Intl.Segmenter === "function") {
      let offset = 0;
      boundaries = [...new Intl.Segmenter(undefined, { granularity: "grapheme" }).segment(text)].map(({ segment }) => {
        offset += Array.from(segment).length;
        return offset;
      });
    } else {
      // Older engines cannot fully segment Indic/Hangul or emoji clusters.
      // Offer only adjacent printable ASCII, where a grapheme break is safe;
      // never pretend an incomplete Unicode heuristic is full segmentation.
      boundaries = [];
      for (let at = 1; at < points.length; at += 1) {
        if (/^[\u0020-\u007e]{2}$/u.test(points[at - 1] + points[at])) boundaries.push(at);
      }
    }
    return boundaries.filter((at) => points.slice(0, at).join("").trim() && points.slice(at).join("").trim());
  }
  function previewSplit(index) {
    if (!splitDraft?.offsets.length) return;
    splitDraft.index = Math.max(0, Math.min(splitDraft.offsets.length - 1, index));
    splitGeneration += 1;
    const at = splitDraft.offsets[splitDraft.index];
    const points = Array.from(splitDraft.text);
    const before = points.slice(0, at).join("").trim();
    const after = points.slice(at).join("").trim();
    $("split-position").value = splitDraft.index;
    $("split-position-value").value = `${at} / ${points.length} characters`;
    $("split-position").setAttribute("aria-valuetext", `First line: ${before}. Second line: ${after}`);
    $("split-before").textContent = before;
    $("split-after").textContent = after;
    $("split-words").querySelectorAll("button").forEach((button) => button.setAttribute("aria-pressed", String(Number(button.dataset.splitAt) === at)));
  }
  function openLineSplit(id, opener) {
    const line = allLines().find((item) => item.id === id);
    if (busy || chatPending || !line || isBreak(line)) return;
    splitDraft = { id, text: line.text, songId: state.song_id, revision: state.revision, offsets: splitOffsets(line.text), index: 0 };
    splitGeneration += 1;
    $("split-source").value = line.text;
    $("split-words").replaceChildren();
    // A chip chooses the boundary after this exact word/punctuation, retaining
    // original whitespace and punctuation in the immutable source.
    for (const match of line.text.matchAll(/\S+/gu)) {
      const at = Array.from(line.text.slice(0, match.index + match[0].length)).length;
      const index = splitDraft.offsets.indexOf(at);
      if (index < 0) continue;
      const button = el("button", "quiet", `${match[0]} |`);
      button.type = "button";
      button.dataset.splitAt = String(at);
      button.setAttribute("aria-label", `Split after ${match[0]}`);
      button.addEventListener("click", () => previewSplit(index));
      $("split-words").append(button);
    }
    $("split-position").max = Math.max(0, splitDraft.offsets.length - 1);
    $("split-position").value = 0;
    $("split-before").textContent = "";
    $("split-after").textContent = "";
    $("split-position-value").value = "";
    $("split-status").textContent = splitDraft.offsets.length
      ? "Preview only. Both lines keep their voices and hidden setting. Nothing changes until you choose Split."
      : "This line has no safe split point with text on both sides. Cancel and use Edit, or try a newer browser for more character support.";
    const middle = Array.from(line.text).length / 2;
    const chipOffsets = [...$("split-words").children].map((button) => Number(button.dataset.splitAt));
    const candidates = chipOffsets.length ? chipOffsets : splitDraft.offsets;
    if (candidates.length) {
      const at = candidates.reduce((best, point) => Math.abs(point - middle) < Math.abs(best - middle) ? point : best);
      previewSplit(splitDraft.offsets.indexOf(at));
    }
    updateControls();
    openDialog("split-dialog", opener);
    // Focus the range, not the readonly source, so touch does not need a keyboard.
    if (!$("split-position").disabled) $("split-position").focus({ preventScroll: true });
  }
  $("split-line").addEventListener("click", (event) => {
    if (selected.size === 1) openLineSplit([...selected][0], event.currentTarget);
  });
  $("split-position").addEventListener("input", () => previewSplit(Number($("split-position").value)));
  function splitAtCaret() {
    if (!splitDraft?.offsets.length || busy || chatPending) return;
    // DOM carets count UTF-16 units; the API counts Unicode codepoints.
    const at = Array.from(splitDraft.text.slice(0, $("split-source").selectionStart)).length;
    const index = splitDraft.offsets.indexOf(at);
    if (index >= 0) previewSplit(index);
    else $("split-status").textContent = "Choose a point between complete characters, with text on both sides. The previous safe preview is kept.";
  }
  ["click", "select", "keyup"].forEach((event) => $("split-source").addEventListener(event, splitAtCaret));
  $("split-line-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    if (!splitDraft?.offsets.length || busy || chatPending) return;
    if (state.song_id !== splitDraft.songId || state.revision !== splitDraft.revision) {
      $("split-status").textContent = "The sheet changed while choosing a split. Your source and preview are kept. Cancel and reopen the intended line before splitting.";
      return;
    }
    const draft = splitDraft;
    const generation = splitGeneration;
    const ok = await action("split_line", { id: draft.id, at: draft.offsets[draft.index] }, draft.revision);
    if (draft !== splitDraft || generation !== splitGeneration || !$("split-dialog").open) {
      if (ok) notify("Your submitted split was saved. Any newer split preview is kept.");
      return;
    }
    if (ok) $("split-dialog").close();
    else $("split-status").textContent = "Split was not confirmed. Your source and preview are kept. Check the latest sheet before trying again.";
  });

  $("add-singer").addEventListener("submit", async (event) => {
    event.preventDefault();
    const name = $("singer-name").value.trim();
    if (name && await action("add_vocalist", { name })) $("singer-name").value = "";
  });
  $("song-title").addEventListener("change", () => { if ($("song-title").value !== state?.title) void action("update_song", { title: $("song-title").value.trim() || "Untitled song" }); });
  $("song-artist").addEventListener("change", () => { if ($("song-artist").value !== state?.artist) void action("update_song", { artist: $("song-artist").value.trim() }); });
  ["song-title", "song-artist"].forEach((id) => $(id).addEventListener("keydown", (event) => { if (event.key === "Enter") event.target.blur(); }));
  $("undo").addEventListener("click", () => { void action("undo"); });
  $("all-singers").addEventListener("click", () => checkChoices(true));
  $("no-singers").addEventListener("click", () => checkChoices(false));
  $("apply-assignment").addEventListener("click", () => {
    const ids = [...document.querySelectorAll('[name="assigned-vocalist"]:checked')].map((node) => node.value);
    void action("assign_lines", { line_ids: [...selected], vocalist_ids: ids });
  });
  $("clear-assignment").addEventListener("click", () => { void action("assign_lines", { line_ids: [...selected], vocalist_ids: [] }); });
  $("clear-selection").addEventListener("click", () => { selected.clear(); assignmentDraft = null; anchor = null; renderSelection(); });
  document.addEventListener("keydown", (event) => {
    if (event.key === "Escape" && !document.querySelector("dialog[open]") && !event.target.matches("input,textarea")) { selected.clear(); assignmentDraft = null; anchor = null; if (state) renderSelection(); }
  });
  $("new-song").addEventListener("click", async () => {
    const generation = setupGeneration, draftSession = importSession;
    if (await action("new_song", {}) && generation === setupGeneration && draftSession === importSession
      && $("setup-dialog").open && !$("import-dialog").open) {
      applyMode("assignment");
      $("setup-dialog").close();
      openImport($("open-setup"));
      $("import-new").checked = false;
      $("import-title").focus();
      void saveSettings({ mode: "assignment" });
    }
  });
  $("search-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    const query = $("lyrics-search").value.trim();
    if (!query) return;
    const sequence = ++searchSequence;
    $("search-submit").disabled = true;
    $("search-status").textContent = "Searching song pages…";
    $("search-results").replaceChildren();
    try {
      const data = await api(`/api/lyrics/search?q=${encodeURIComponent(query)}`);
      if (sequence !== searchSequence || !$("search-dialog").open) return;
      const results = Array.isArray(data.results) ? data.results : [];
      results.forEach((result) => {
        const source = safeSource(result.url);
        if (!source) return;
        const row = el("div", "search-result");
        const buttons = el("div", "button-row");
        const preview = el("button", "quiet", "Preview lyrics");
        preview.addEventListener("click", () => {
          openImport(preview);
          $("import-url").value = source;
          $("url-form").requestSubmit();
        });
        const link = el("a", "", "Source page ↗");
        link.href = source; link.target = "_blank"; link.rel = "noopener noreferrer";
        buttons.append(preview, link);
        row.append(el("strong", "", result.title || "Song page"), buttons);
        $("search-results").append(row);
      });
      $("search-status").textContent = `${results.length ? `${results.length} results.` : "No song pages found."} ${data.notice || "Preview a result, or use Paste lyrics / exact URL below."}`;
    } catch (error) { if (sequence === searchSequence && $("search-dialog").open) $("search-status").textContent = `Search unavailable: ${error.message} Use Paste lyrics / exact URL below.`; }
    finally { if (sequence === searchSequence) $("search-submit").disabled = false; }
  });
  $("lyrics-search").addEventListener("input", () => {
    searchSequence += 1;
    if ($("search-submit").disabled) $("search-status").textContent = "Query changed. Choose Search for the new song.";
    $("search-submit").disabled = false;
  });
  $("print").addEventListener("click", () => window.print());
  $("export-json").addEventListener("click", () => {
    if (!state) return;
    const blob = new Blob([JSON.stringify(state, null, 2)], { type: "application/json" });
    const url = URL.createObjectURL(blob);
    const link = el("a");
    link.href = url;
    link.download = `${(state.title || "vocal-split").replace(/[^a-z0-9_-]+/gi, "-").slice(0, 80)}.json`;
    document.body.append(link);
    link.click();
    link.remove();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  });
  $("import-json").addEventListener("click", () => $("json-file").click());
  $("json-file").addEventListener("change", async () => {
    const file = $("json-file").files[0];
    $("json-file").value = "";
    if (!file) return;
    try {
      if (file.size > 5 * 1024 * 1024) throw new Error("Choose an arrangement JSON file smaller than 5 MB.");
      const data = JSON.parse(await file.text());
      if (!validDocument(data)) throw new Error("That file is not a Vocal Split arrangement. No changes were made.");
      if (window.confirm(`Replace the current song and vocalists with “${data.title}” from this file?`)) await action("restore_document", { document: data });
    } catch (error) { notify(error.message, true); }
  });
  function openImport(opener) {
    importSession += 1;
    openDialog("import-dialog", opener);
  }
  $("open-import").addEventListener("click", (event) => openImport(event.currentTarget));
  ["close-import", "cancel-import"].forEach((id) => $(id).addEventListener("click", () => $("import-dialog").close()));
  $("import-dialog").addEventListener("close", () => {
    importSession += 1;
    previewSequence += 1;
    if (previewPending) $("import-status").textContent = "Preview paused. Your draft is kept; choose Preview to fetch again, or use your kept draft.";
    previewPending = false;
    $("preview-url").disabled = false;
    updateControls();
  });
  $("url-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    const sequence = ++previewSequence;
    previewPending = true;
    previewUnresolved = true;
    updateControls();
    $("preview-url").disabled = true;
    $("import-status").textContent = "Fetching a preview. Your current arrangement is unchanged…";
    try {
      const preview = await api("/api/lyrics/import", { method: "POST", body: JSON.stringify({ url: $("import-url").value.trim() }) });
      if (sequence !== previewSequence || !$("import-dialog").open) return;
      $("import-title").value = preview.title || "";
      $("import-artist").value = preview.artist || "";
      $("import-text").value = preview.text || "";
      previewSource = preview.source_url || null;
      previewUnresolved = false;
      $("import-status").textContent = "Preview ready. Check the lyrics, then import as a new song or replace the current one.";
    } catch (error) { if (sequence === previewSequence) $("import-status").textContent = `Preview unavailable: ${error.message} Your previous draft below is unchanged. Preview again, paste lyrics, or choose Use kept draft.`; }
    finally {
      if (sequence === previewSequence) {
        previewPending = false;
        $("preview-url").disabled = false;
        updateControls();
      }
    }
  });
  $("import-url").addEventListener("input", () => {
    previewSequence += 1;
    previewPending = false;
    previewUnresolved = true;
    $("preview-url").disabled = false;
    $("import-status").textContent = "URL changed. Preview it before importing, or choose Use kept draft for the unchanged text below.";
    updateControls();
  });
  $("use-import-draft").addEventListener("click", () => {
    previewSequence += 1;
    previewPending = false;
    previewUnresolved = false;
    $("preview-url").disabled = false;
    $("import-status").textContent = "Kept draft selected. Review the text below before importing.";
    updateControls();
  });
  ["import-title", "import-artist", "import-text"].forEach((id) => $(id).addEventListener("input", () => {
    importSession += 1;
    previewSequence += 1;
    previewPending = false;
    previewUnresolved = false;
    $("preview-url").disabled = false;
    previewSource = null;
    updateControls();
  }));
  $("import-new").addEventListener("change", () => { importSession += 1; });
  $("import-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    if (!$("import-text").value.trim()) return;
    if (busy || chatPending || previewPending || previewUnresolved) return;
    const session = importSession;
    const importNew = $("import-new").checked;
    const args = { title: $("import-title").value.trim(), artist: $("import-artist").value.trim(), text: $("import-text").value, source_url: previewSource };
    if (!$("import-new").checked && state?.sections.length && !window.confirm("Replace the current lyric sheet? Existing line assignments will be removed; your vocalists stay.")) return;
    if (importNew) {
      if (!await action("new_song", {})) return;
      // A second click after an import failure must not create another blank.
      if (session === importSession) {
        $("import-new").checked = false;
        $("import-status").textContent = "New blank song created. Importing your lyrics into it…";
      }
    }
    const ok = await action("import_lyrics", args);
    // A completed mutation still counts, but must not erase a newer draft.
    if (session !== importSession || !$("import-dialog").open) {
      if (ok) notify("Your submitted lyrics were imported. The newer draft is kept.");
      return;
    }
    if (ok) {
      selected.clear(); anchor = null; renderSelection();
      ["import-dialog", "search-dialog", "setup-dialog"].forEach((id) => { if ($(id).open) $(id).close(); });
      $("import-form").reset(); $("url-form").reset(); previewSource = null;
      previewPending = false; previewUnresolved = false; updateControls();
      $("import-status").textContent = "Nothing changes until you choose Import lyrics.";
      requestAnimationFrame(() => { $("lyric-sheet").focus({ preventScroll: true }); });
    }
    else $("import-status").textContent = "Import was not confirmed. Your draft is kept. Inspect the sheet before trying again.";
  });
  $("chat-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    const value = $("chat-message").value;
    if (value.trim() && !busy && !chatPending && agentReady && !liveActive) { $("chat-message").value = ""; if (!await sendChat(value)) $("chat-message").value = value; }
  });
  $("chat-message").addEventListener("keydown", (event) => { if (event.key === "Enter" && !event.shiftKey && !event.isComposing) { event.preventDefault(); $("chat-form").requestSubmit(); } });
  $("microphone").addEventListener("click", () => {
    if (!recognition || liveActive) return;
    if (listening) { recognition.stop(); return; }
    finalSpeech = "";
    speechFailed = false;
    speechContext = { revision: state.revision, selection: JSON.stringify([...selected]) };
    window.speechSynthesis?.cancel();
    try { recognition.start(); }
    catch { $("voice-status").textContent = "Speech input could not start. Check microphone permission or type a message instead."; }
  });
  $("speak-replies").addEventListener("change", () => { if (!$("speak-replies").checked) window.speechSynthesis?.cancel(); });
  $("stop-speaking").addEventListener("click", () => window.speechSynthesis?.cancel());
  document.addEventListener("visibilitychange", () => {
    if (document.hidden) pauseScroll();
    if (document.hidden && recognition) { speechFailed = true; recognition.abort(); }
    if (!document.hidden) void poll();
  });
  window.addEventListener("pagehide", () => {
    pauseScroll();
    disposed = true;
    clearInterval(pollingTimer);
    clearInterval(performanceTimer);
    clearTimeout(noticeTimer);
    clearTimeout(accountTimer);
    if (recognition) { speechFailed = true; recognition.abort(); }
    window.speechSynthesis?.cancel();
  });
  window.addEventListener("pageshow", (event) => {
    if (event.persisted) {
      disposed = false;
      pollingTimer = setInterval(() => { void poll(); }, 3000);
      if (performanceSupported) performanceTimer = setInterval(() => { void pollPerformance(); }, 750);
      void poll(); void pollPerformance();
      if ($("assistant-dialog").open) void loadAccount();
    }
  });

  window.VocalSplit = {
    get browserId() { return browserId; },
    get state() { return state; },
    getState: () => state,
    getSelection: () => [...selected],
    acceptState,
    chatBubble,
    setLiveActive: (value) => {
      liveActive = Boolean(value);
      $("open-assistant").classList.toggle("live-active", liveActive);
      $("open-assistant").setAttribute("aria-label", liveActive ? "Live active / Chat" : "Chat / Live");
      $("open-assistant").title = liveActive ? "Live active / Chat" : "Chat / Live";
      if (liveActive && recognition) { speechFailed = true; recognition.abort(); }
      if (liveActive) window.speechSynthesis?.cancel();
      updateControls();
    },
  };

  async function init() {
    const header = document.querySelector(".app-header");
    const stageMore = $("stage-more");
    const compactStage = matchMedia("(max-width:700px)");
    stageMore.open = !compactStage.matches;
    compactStage.addEventListener("change", () => { stageMore.open = !compactStage.matches; });
    // One input and one set of listeners retain the song/revision gesture fence
    // across rotation. Never clone controls or commit a value during relocation.
    const inlineSpeed = matchMedia("(min-width:768px)");
    const controls = $("speed-controls");
    let hiddenSpeedFocus = null;
    let placingSpeed = false;
    controls.addEventListener("focusout", (event) => {
      // CSS can hide the inline slot before the media-query listener runs.
      if (!placingSpeed && !event.relatedTarget && !inlineSpeed.matches && $("speed-inline-host").contains(controls)) hiddenSpeedFocus = event.target;
    });
    $("speed-control").addEventListener("focusout", (event) => {
      if (!placingSpeed && !event.relatedTarget && inlineSpeed.matches) hiddenSpeedFocus = event.target;
    });
    const placeSpeed = () => {
      const active = document.activeElement;
      const focus = controls.contains(active) || active === $("speed-control") ? active : hiddenSpeedFocus;
      const focused = controls.contains(focus);
      const triggerFocused = focus === $("speed-control");
      const closing = inlineSpeed.matches && $("speed-dialog").open;
      // Moving/focusing nodes also emits focusout. Those restoration events
      // must never seed the next resize with the old, now-hidden trigger.
      placingSpeed = true;
      try {
        (inlineSpeed.matches ? $("speed-inline-host") : $("speed-dialog-host")).append(controls);
        if (closing) $("speed-dialog").close();
        if (triggerFocused && inlineSpeed.matches) $("scroll-speed").focus({ preventScroll: true });
        else if (focused && inlineSpeed.matches) focus.focus({ preventScroll: true });
        else if (focused) (compactStage.matches ? stageMore.querySelector("summary") : $("speed-control")).focus({ preventScroll: true });
      } finally { hiddenSpeedFocus = null; placingSpeed = false; }
    };
    placeSpeed();
    inlineSpeed.addEventListener("change", placeSpeed);
    const measureChrome = () => {
      document.documentElement.style.setProperty("--header-height", `${header.getBoundingClientRect().height}px`);
      document.documentElement.style.setProperty("--chrome-height", `${header.getBoundingClientRect().height}px`);
    };
    measureChrome();
    if (window.ResizeObserver) {
      const observer = new ResizeObserver(measureChrome);
      observer.observe(header);
    } else window.addEventListener("resize", measureChrome);
    configureSpeech();
    await Promise.all([
      api("/api/state").then((data) => { acceptState(data); saved("All changes saved"); }).catch((error) => {
        saved("Not connected");
        $("sections").replaceChildren(el("p", "empty-state", "The local arrangement server is not responding. Keep this tab open; it will reconnect automatically."));
        notify(error.message, true);
      }),
      loadStatus(),
      loadLibrary(),
    ]);
    pollingTimer = setInterval(() => { void poll(); }, 3000);
    if (!disposed) {
      performanceTimer = setInterval(() => { void pollPerformance(); }, 750);
      void pollPerformance();
    }
  }
  void init();
})();
