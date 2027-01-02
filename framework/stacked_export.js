// Source rows stay in the file once. Views and pages refer back to those rows.
function stackedSignalChanged(row, previous, col) {
  if (!previous) return false;
  const current = row[col], prior = previous[col];
  if (current == null || prior == null) return (current == null) !== (prior == null);
  return current !== prior;
}

function stackedRoundedMilliseconds(later, earlier) {
  // Use the same half-millisecond rounding as the live grid.
  const errorMs = (Math.abs(later) + Math.abs(earlier)) * Number.EPSILON * 1000;
  return Math.floor((later - earlier) * 1000 + errorMs + 0.5);
}

function buildStackedEvents(ordered, selected, compared, mode, time, origin) {
  const events = [];
  if (!selected.length) return events;
  let previous = null;
  let previousTime = NaN;
  for (const row of ordered) {
    // The export carries the normalized CSV cells as JSON nulls.
    // Filter before comparison so blank gaps cannot create false changes.
    if (mode !== "Full" && selected.every(col => row[col] == null)) continue;
    const prior = previous;
    previous = row;
    if (mode !== "Full" && prior && !compared.some(col => stackedSignalChanged(row, prior, col))) continue;
    const seconds = row[time];
    const elapsedMs = stackedRoundedMilliseconds(seconds, origin);
    const elapsed = elapsedMs === 0 ? "0" : (elapsedMs / 1000).toFixed(3);
    const delta = events.length ? stackedRoundedMilliseconds(seconds, previousTime) : "-";
    events.push({row, previous: prior, elapsed, delta});
    previousTime = seconds;
  }
  return events;
}

function renderStacked({parentElement: root, data}) {
  const {columns, rows, pageSize, timeColumn, origin, viewModes, presetNameLimit} = data;
  const offsets = new Map(columns.map((name, i) => [name, i + 1]));
  const time = columns.length + 1;
  const timingHeaders = ["Seconds elapsed", "Dt [ms]"];
  const fields = columns.filter(name => ![timeColumn, ...timingHeaders, "_source_row"].includes(name));
  const availableFields = new Set(fields);
  const ordered = rows.filter(row => Number.isFinite(row[time])).sort((a, b) => a[time] - b[time]);
  const originalPayload = root.querySelector('script[type="application/json"]');
  const reportDetails = root.querySelector(".stacked-report-details");
  const nameComparison = new Intl.Collator("und", {usage: "search", sensitivity: "accent"});
  let presets = data.presets.slice();
  let view = {selected: data.selected, mode: data.mode, exclusions: data.exclusions, active: data.active};
  let lastPresetId = view.active;
  let picked = [];
  let page = 0;
  let events = [];
  let candidates = [];
  let filters = new Map(data.filters);
  const checklists = new Set(data.checklists);
  const floats = new Set(data.floats);
  const matches = new Map();

  function keepRow(row, skip) {
    for (const [index, rule] of matches) {
      if (index === skip) continue;
      const value = row[index];
      if (rule.operator) {
        if (value == null) return false;
        const passes = rule.operator === "gt" ? value > rule.threshold : value < rule.threshold;
        if (!passes) return false;
      } else if (rule.values.has(value) === rule.all) return false;
    }
    return true;
  }

  function updateFilters() {
    rebuildEvents();
    renderTable();
    status("Changes ready to download.");
  }

  function openChecklist(name, trigger) {
    const dialog = node(ui, "dialog", null, "stacked-checklist");
    dialog.setAttribute("aria-label", "Filter " + name);
    const menu = new StackedChecklist();
    const index = offsets.get(name);
    let valuesInView;
    dialog.onclose = () => {
      menu.destroy();
      dialog.remove();
      if (trigger.isConnected) trigger.focus();
    };
    menu.create(name, request => {
      if ("rule" in request) {
        if (request.rule) filters.set(name, request.rule);
        else filters.delete(name);
        updateFilters();
        return;
      }
      if (!valuesInView) {
        valuesInView = new Set();
        for (const event of candidates) {
          if (keepRow(event.row, index)) valuesInView.add(event.row[index]);
        }
      }
      const query = request.query.toLowerCase();
      const values = [];
      let skip = request.offset;
      for (const value of valuesInView) {
        if (!String(value ?? "(Blank)").toLowerCase().includes(query)) continue;
        if (skip) { skip--; continue; }
        values.push(value);
        if (values.length > 100) break;
      }
      menu.show({id: request.id, values: values.slice(0, 100), more: values.length > 100,
                 rule: filters.get(name)});
    }, () => dialog.close(), floats.has(name), checklists.has(name), filters.get(name));
    dialog.append(menu.panel);
    dialog.showModal();
    menu.open();
  }

  function node(parent, tag, text, className) {
    const element = document.createElement(tag);
    if (text != null) element.textContent = text;
    if (className) element.className = className;
    parent.append(element);
    return element;
  }

  function button(parent, label, action, className) {
    const element = node(parent, "button", label, className);
    element.type = "button";
    element.onclick = action;
    return element;
  }

  function field(parent, title, tag) {
    const label = node(parent, "label", null, "stacked-field");
    node(label, "span", title);
    const control = node(label, tag);
    control.setAttribute("aria-label", title);
    return control;
  }

  function options(select, choices, value) {
    select.replaceChildren(...choices.map(([id, name]) => new Option(name, id)));
    select.value = value;
  }

  function sortedPresets(library) {
    return library.slice().sort((a, b) => a.name.localeCompare(b.name, undefined, {sensitivity: "base"}));
  }

  function trimExclusions(config) {
    return config.selected.filter(name => config.exclusions.includes(name))
      .slice(0, Math.max(0, config.selected.length - 1));
  }

  function sameSettings(left, right) {
    return left.mode === right.mode &&
      JSON.stringify(left.selected) === JSON.stringify(right.selected) &&
      JSON.stringify(left.exclusions) === JSON.stringify(right.exclusions);
  }

  function settingsFromPreset(preset, mode) {
    const config = {
      selected: preset.columns.filter(name => availableFields.has(name)),
      mode: preset.view_mode ?? mode,
      exclusions: preset.exclusions,
    };
    config.exclusions = trimExclusions(config);
    return config;
  }

  function describeOmissions(preset, config) {
    const missing = preset.columns.filter(name => !config.selected.includes(name));
    const omitted = preset.exclusions.filter(name => !config.exclusions.includes(name));
    return [
      missing.length && "Unavailable columns: " + missing.join(", "),
      omitted.length && "Omitted exclusions: " + omitted.join(", "),
    ].filter(Boolean).join(". ");
  }

  function rebuildEvents(ids = picked.map(event => event.row[0])) {
    matches.clear();
    for (const [name, rule] of filters) {
      if (view.selected.includes(name)) {
        matches.set(offsets.get(name), rule.operator ? rule : {all: rule.all, values: new Set(rule.values)});
      } else {
        filters.delete(name);
      }
    }
    const selected = view.selected.map(name => offsets.get(name));
    const compared = (view.mode === "Stacked by Left" ? view.selected.slice(0, 1)
      : view.selected.filter(name => !view.exclusions.includes(name))).map(name => offsets.get(name));
    candidates = buildStackedEvents(ordered, selected, compared.length ? compared : selected.slice(0, 1),
      view.mode, time, origin);
    // Preserve the original predecessor for highlights and use the prior match for timing.
    events = candidates;
    if (matches.size) {
      events = candidates.filter(event => keepRow(event.row));
      events.forEach((event, i) => {
        event.delta = i ? stackedRoundedMilliseconds(event.row[time], events[i - 1].row[time]) : "-";
      });
    }
    // Resolve only the two saved IDs when rebuilding the view, never scan all events on a click.
    const indices = ids.map(id => events.findIndex(event => event.row[0] === id)).filter(i => i >= 0);
    picked = indices.map(i => events[i]);
    const index = indices.at(-1) ?? -1;
    page = index < 0 ? 0 : Math.floor(index / pageSize);
  }

  function status(text) {
    downloadStatus.textContent = text;
  }

  function commitView(config, active, resetFilters = false) {
    const changed = resetFilters || !sameSettings(config, view);
    const activeChanged = active !== view.active;
    const expanding = config.mode !== view.mode &&
      (view.mode === "Stacked by Left" || config.mode === "Full");
    view = {...config, active};
    if (changed) {
      rebuildEvents();
      renderTable({restoreSelection: expanding});
    }
    renderToolbar();
    return changed || activeChanged;
  }

  function applyPreset(id) {
    const preset = presets.find(item => item.id === id);
    if (!preset) return;
    const config = settingsFromPreset(preset, view.mode);
    if (!config.selected.length) {
      notice.textContent = "None of this preset’s display columns are loaded.";
      renderToolbar();
      return;
    }
    lastPresetId = id;
    notice.textContent = describeOmissions(preset, config);
    const filtered = filters.size > 0;
    filters.clear();
    if (commitView(config, id, filtered)) status("Changes ready to download.");
  }

  function downloadCopy() {
    const saved = {...data, ...view, source: picked.at(-1)?.row[0] ?? null,
      firstSource: picked.length === 2 ? picked[0].row[0] : null, presets, filters: [...filters]};
    const copy = document.documentElement.cloneNode(true);
    const savedRoot = copy.querySelector('[data-renderer="renderStacked"]');
    // Rebuild all interactive controls when the copy opens. Keep one payload and the original report details.
    savedRoot.querySelector(".stacked-ui").remove();
    savedRoot.querySelector(".stacked-report-details")?.removeAttribute("open");
    savedRoot.querySelector('script[type="application/json"]').textContent =
      JSON.stringify(saved).replace(/</g, "\\u003c");
    saveFile(new Blob(["<!doctype html>\n", copy.outerHTML], {type: "text/html;charset=utf-8"}),
      "Stacked-Values-updated.html");
    status("Updated HTML download started.");
  }

  function saveFile(blob, filename) {
    const url = URL.createObjectURL(blob);
    const link = node(document.body, "a");
    link.href = url;
    link.download = filename;
    link.click();
    link.remove();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  }

  function downloadSvg() {
    // The rendered table already contains the correct page, formatting and change flags.
    const table = tableArea.querySelector(".stacked-scroll table");
    if (!table) return;
    const parts = [];
    let bytes = 0;
    const encoder = new TextEncoder();
    function append(markup) {
      const chunk = encoder.encode(markup);
      bytes += chunk.length;
      if (bytes > data.svgLimitBytes) {
        status("SVG exceeds the export size limit. Select fewer columns and try again.");
        return false;
      }
      parts.push(chunk);
      return true;
    }

    // Match the live SVG's monospace sizing and allow space for wider fallback glyphs.
    const widths = Array(table.rows[0].cells.length).fill(72);
    const textOf = cell => cell.textContent.replace(/\r\n|[\r\n\t]/g, " ")
      .replace(/[\x00-\x1f\ufffe\uffff]/g, "");
    for (const row of table.rows) {
      for (const cell of row.cells) {
        let w = 24;
        for (const c of textOf(cell)) w += c.codePointAt(0) > 127 ? 18 : 9;
        widths[cell.cellIndex] = Math.max(widths[cell.cellIndex], w);
      }
    }
    const width = widths.reduce((a, b) => a + b);
    const height = 34 + 28 * (table.rows.length - 1);
    if (!append(`<svg xmlns="http://www.w3.org/2000/svg" width="${width}" height="${height}" ` +
      `viewBox="0 0 ${width} ${height}" xml:space="preserve" font-family="Courier New, monospace" ` +
      `font-size="14" fill="#17243a"><rect width="${width}" height="${height}" fill="#ffffff"/>` +
      `<rect width="${width}" height="34" fill="#eaf2fb"/>`)) return;

    let y = 0;
    for (const row of table.rows) {
      const header = row.rowIndex === 0;
      let x = 0;
      let markup = "";
      for (const cell of row.cells) {
        const w = widths[cell.cellIndex];
        const changed = cell.classList.contains("stacked-change");
        if (changed) {
          markup += `<rect x="${x}" y="${y}" width="${w}" height="28" fill="#fef3c7"/>`;
        }
        const text = textOf(cell).replaceAll("&", "&amp;").replaceAll("<", "&lt;").replaceAll(">", "&gt;");
        if (text) {
          const bold = header || changed ? ' font-weight="bold"' : "";
          const color = changed ? ' fill="#613b09"' : "";
          markup += `<text x="${x + 12}" y="${y + (header ? 22 : 19)}"${bold}${color}>${text}</text>`;
        }
        x += w;
      }
      if (!append(markup)) return;
      y += header ? 34 : 28;
    }
    let grid = `<g stroke="#cbd5e1" fill="none"><rect width="${width}" height="${height}"/>`;
    let x = 0;
    for (const w of widths.slice(0, -1)) {
      x += w;
      grid += `<line x1="${x}" y1="0" x2="${x}" y2="${height}"/>`;
    }
    for (let top = 34; top < height; top += 28) {
      grid += `<line x1="0" y1="${top}" x2="${width}" y2="${top}"/>`;
    }
    if (!append(grid + "</g></svg>")) return;
    saveFile(new Blob(parts, {type: "image/svg+xml"}), "Stacked-Values.svg");
    status("SVG download started.");
  }

  const ui = node(root, "div", null, "stacked-ui");
  root.insertBefore(ui, reportDetails ?? originalPayload);
  const toolbar = node(ui, "div", null, "stacked-toolbar");
  const presetPicker = field(toolbar, "Preset", "select");
  presetPicker.onchange = () => applyPreset(presetPicker.value);
  const configure = button(toolbar, "Configure", () => openEditor(configure), "stacked-primary");
  button(toolbar, "Download updated HTML", downloadCopy);
  const svgButton = button(toolbar, "Download SVG", downloadSvg);
  svgButton.title = "Save all rows on the current table page, including rows reached by scrolling.";
  const downloadStatus = node(toolbar, "span", null, "stacked-status");
  downloadStatus.setAttribute("role", "status");
  const notice = node(ui, "p", null, "stacked-notice");
  notice.setAttribute("role", "status");
  const skipped = rows.length - ordered.length;
  if (skipped) {
    node(ui, "p", "Skipped " + skipped.toLocaleString() + (skipped === 1 ? " row" : " rows") +
      " with missing or invalid % Time readings.", "stacked-notice");
  }
  const tableArea = node(ui, "div", null, "stacked-table-area");
  const editor = node(ui, "dialog", null, "stacked-editor");
  editor.setAttribute("aria-labelledby", "stacked-editor-title");
  let editorTrigger;
  editor.addEventListener("close", () => {
    (editorTrigger.isConnected ? editorTrigger : configure).focus();
  });

  function renderToolbar() {
    options(presetPicker, [["", "Custom view"], ...sortedPresets(presets).map(item => [item.id, item.name])],
      view.active ?? "");
    presetPicker.options[0].disabled = true;
    presetPicker.disabled = !presets.length;
  }

  function renderTable({focusPageControl, restoreSelection = false} = {}) {
    tableArea.replaceChildren();
    svgButton.disabled = !events.length;
    if (!view.selected.length) {
      const empty = node(tableArea, "div", null, "stacked-empty");
      node(empty, "p", "Choose which columns to show in the event table.");
      const choose = button(empty, "Choose columns", () => openEditor(choose));
      return;
    }
    if (!ordered.length) {
      node(tableArea, "p", "The event table needs at least one numeric % Time reading in the current view.");
      return;
    }

    const strip = node(tableArea, "div", null, "stacked-table-strip");
    const highlightChanges = view.mode === "Stacked by All";
    const count = node(strip, "span", events.length.toLocaleString() + " events · " +
      rows.length.toLocaleString() + " filtered rows · " + view.mode +
      (highlightChanges ? " · Highlighted cells triggered the row" : ""));
    count.setAttribute("role", "status");
    const pages = Math.ceil(events.length / pageSize);
    if (pages > 1) {
      const pagination = node(strip, "nav", null, "stacked-pagination");
      pagination.setAttribute("aria-label", "Event pages");
      const previous = button(pagination, "Previous", () => {page--; renderTable({focusPageControl: "previous"});});
      previous.disabled = page === 0;
      node(pagination, "span", "Page " + (page + 1) + " of " + pages);
      const next = button(pagination, "Next", () => {page++; renderTable({focusPageControl: "next"});});
      next.disabled = page + 1 === pages;
      if (focusPageControl) {
        const focusNext = focusPageControl === "next" ? !next.disabled : previous.disabled;
        (focusNext ? next : previous).focus();
      }
    }
    if (filters.size) {
      button(strip, "Clear all filters", () => {filters.clear(); updateFilters();});
    }

    const measurement = node(tableArea, "p", null, "stacked-measurement");
    measurement.setAttribute("role", "status");
    const scroll = node(tableArea, "div", null, "stacked-scroll");
    scroll.tabIndex = 0;
    scroll.setAttribute("role", "region");
    scroll.setAttribute("aria-label", "Scrollable event table");
    const table = node(scroll, "table");
    table.setAttribute("aria-label", "Stacked event table");
    const head = node(node(table, "thead"), "tr");
    [...timingHeaders, ...view.selected].forEach(name => {
      const cell = node(head, "th");
      cell.scope = "col";
      if (view.selected.includes(name)) {
        const trigger = button(cell, name, () => openChecklist(name, trigger), "stacked-filter-button");
        trigger.setAttribute("aria-label", "Filter " + name);
        trigger.setAttribute("aria-pressed", String(filters.has(name)));
        trigger.setAttribute("aria-haspopup", "dialog");
      } else {
        cell.textContent = name;
      }
    });
    const body = node(table, "tbody");
    const details = node(tableArea, "details", null, "stacked-source-details");
    const summary = node(details, "summary");
    const values = node(details, "dl");
    const visible = new Map();
    let focusRow;

    function showSelection() {
      if (picked.length === 2) {
        // Sort a copy so the preview and saved selection keep their click order.
        const pair = picked.slice().sort((a, b) => a.row[time] - b.row[time]);
        const [first, second] = pair.map(event => event.row[time]);
        const gap = stackedRoundedMilliseconds(second, first);
        let duration = gap + " ms";
        if (second > first + 1) {
          let units = gap / 1000 + " s";
          if (second > first + 60) {
            const minutes = Math.floor(gap / 60000);
            const remainder = gap % 60000;
            units += ", " + minutes + " min " + remainder / 1000 + " s";
          }
          duration += " (" + units + ")";
        }
        const readings = pair.map(event => Number(event.elapsed) + " s");
        measurement.replaceChildren();
        node(measurement, "strong", "Δt = " + duration);
        measurement.append(" · " + readings.join(" → "));
      } else {
        measurement.textContent = "Select a row, then Ctrl + click (⌘ + click on Mac) another row to measure Δt.";
      }
      values.replaceChildren();
      details.hidden = !picked.length;
      if (!picked.length) return;
      summary.textContent = picked.length === 2 ? "Selected source rows" : "Selected source row";
      values.classList.toggle("stacked-pair", picked.length === 2);
      const anchor = view.selected[0];
      for (const name of [timeColumn, anchor, ...columns.filter(c => c !== timeColumn && c !== anchor)]) {
        node(values, "dt", name);
        for (const event of picked) node(values, "dd", event.row[offsets.get(name)]);
      }
    }

    const excluded = new Set(view.exclusions);
    for (const event of events.slice(page * pageSize, (page + 1) * pageSize)) {
      const tr = node(body, "tr");
      tr.tabIndex = -1;
      visible.set(event, tr);
      tr.setAttribute("aria-selected", String(picked.includes(event)));
      function selectRow(click) {
        focusRow.tabIndex = -1;
        tr.tabIndex = 0;
        focusRow = tr;
        const prior = picked;
        picked = stackedSelection(prior, event, click);
        for (const item of new Set([...prior, ...picked])) {
          visible.get(item)?.setAttribute("aria-selected", String(picked.includes(item)));
        }
        showSelection();
        details.open = true;
      }
      tr.onclick = selectRow;
      tr.onkeydown = event => {
        if (event.key === "Enter" || event.key === " ") {
          event.preventDefault();
          selectRow(event);
        } else if (event.key === "ArrowUp" || event.key === "ArrowDown") {
          const next = event.key === "ArrowUp" ? tr.previousElementSibling : tr.nextElementSibling;
          if (!next) return;
          event.preventDefault();
          tr.tabIndex = -1;
          next.tabIndex = 0;
          focusRow = next;
          next.focus();
        }
      };
      node(tr, "td", event.elapsed);
      node(tr, "td", event.delta);
      view.selected.forEach(name => {
        const col = offsets.get(name);
        const changed = highlightChanges && !excluded.has(name) &&
          stackedSignalChanged(event.row, event.previous, col);
        node(tr, "td", event.row[col], changed ? "stacked-change" : undefined);
      });
    }
    if (!events.length) {
      node(tableArea, "p", "No matching events. Adjust the filters or change the view.");
      details.hidden = true;
      return;
    }
    const selectedRow = visible.get(picked.at(-1));
    focusRow = selectedRow ?? body.firstElementChild;
    focusRow.tabIndex = 0;
    showSelection();
    if (restoreSelection && selectedRow) {
      // Align below the sticky header. The browser clamps scrolling at the page end.
      scroll.scrollTop = selectedRow.getBoundingClientRect().top - head.getBoundingClientRect().bottom;
    }
  }

  function openEditor(trigger) {
    editorTrigger = trigger;
    editor.replaceChildren();
    const draft = {...view, selected: view.selected.slice(), exclusions: view.exclusions.slice()};
    let library = presets.slice();
    let targetId = view.active ?? lastPresetId ?? "";
    let managedChanges = false;

    const body = node(editor, "div", null, "stacked-editor-body");
    node(body, "h2", "Configure table").id = "stacked-editor-title";
    const mode = field(body, "View mode", "select");
    options(mode, viewModes.map(value => [value, value]), draft.mode);

    const lists = node(body, "div", null, "stacked-column-lists");
    const availablePanel = node(lists, "div");
    const search = field(availablePanel, "Find columns", "input");
    search.type = "search";
    const available = field(availablePanel, "Available columns", "select");
    available.size = 5;
    function addColumn() {
      if (available.selectedIndex < 0) return;
      const name = available.value;
      draft.selected.push(name);
      renderColumns(name);
    }
    const add = button(availablePanel, "Add column", addColumn);
    available.ondblclick = addColumn;
    available.onchange = () => {add.disabled = available.selectedIndex < 0;};

    const displayedPanel = node(lists, "div");
    const displayed = field(displayedPanel, "Displayed columns", "select");
    displayed.size = 5;
    const columnActions = node(displayedPanel, "div", null, "stacked-actions");
    const up = button(columnActions, "Move up", () => moveColumn(-1));
    const down = button(columnActions, "Move down", () => moveColumn(1));
    const remove = button(columnActions, "Remove", () => {
      const index = displayed.selectedIndex;
      draft.selected.splice(index, 1);
      renderColumns(draft.selected[Math.min(index, draft.selected.length - 1)]);
    });
    const exclude = field(displayedPanel, "Exclude from change detection", "input");
    exclude.type = "checkbox";
    exclude.parentElement.classList.add("stacked-exclusion");
    exclude.onchange = () => {
      draft.exclusions = exclude.checked ? [...draft.exclusions, displayed.value]
        : draft.exclusions.filter(name => name !== displayed.value);
      renderColumns(displayed.value);
    };

    function renderAvailable() {
      const query = search.value.trim().toLowerCase();
      const shown = new Set(draft.selected);
      const visible = fields.filter(name => !shown.has(name) && name.toLowerCase().includes(query));
      options(available, visible.map(name => [name, name]), visible.includes(available.value)
        ? available.value : visible[0]);
      add.disabled = available.selectedIndex < 0;
    }

    function renderColumnActions() {
      const index = displayed.selectedIndex;
      columnActions.hidden = index < 0;
      up.disabled = index <= 0;
      down.disabled = index < 0 || index === draft.selected.length - 1;
      exclude.parentElement.hidden = draft.mode !== "Stacked by All" || index < 0;
      exclude.checked = draft.exclusions.includes(displayed.value);
      exclude.disabled = !exclude.checked && draft.exclusions.length >= draft.selected.length - 1;
    }

    function renderColumns(focused) {
      draft.exclusions = trimExclusions(draft);
      renderAvailable();
      options(displayed, draft.selected.map((name, index) => [name, name +
        (index === 0 ? " · Anchor" : "") + (draft.mode === "Stacked by All" && draft.exclusions.includes(name)
          ? " · Excluded" : "")]), focused ?? draft.selected[0]);
      renderColumnActions();
    }

    function moveColumn(step) {
      const index = displayed.selectedIndex;
      const name = draft.selected[index];
      draft.selected[index] = draft.selected[index + step];
      draft.selected[index + step] = name;
      renderColumns(name);
    }

    search.oninput = renderAvailable;
    displayed.onchange = renderColumnActions;
    mode.onchange = () => {
      draft.mode = mode.value;
      renderColumns(displayed.value);
    };

    const management = node(body, "details", null, "stacked-preset-editor");
    node(management, "summary", "Manage presets");
    const target = field(management, "Manage preset", "select");
    const name = field(management, "Preset name", "input");
    target.onchange = () => {
      targetId = target.value;
      renderPresetManager();
    };
    const presetActions = node(management, "div", null, "stacked-actions");
    button(presetActions, "Save as new preset", () => savePreset("new"));
    const update = button(presetActions, "Update preset", () => savePreset("update"));
    const rename = button(presetActions, "Rename", () => savePreset("rename"));
    const removePreset = button(presetActions, "Delete", () => {
      confirmation.hidden = false;
      prompt.textContent = "Delete “" + library.find(item => item.id === targetId).name + "” from this report?";
      confirmDelete.focus();
    }, "stacked-danger");
    const feedback = node(management, "p", null, "stacked-notice");
    feedback.setAttribute("role", "status");
    const confirmation = node(management, "div", null, "stacked-actions stacked-confirmation");
    const prompt = node(confirmation, "span");
    const confirmDelete = button(confirmation, "Delete preset", () => {
      library = library.filter(item => item.id !== targetId);
      if (draft.active === targetId) draft.active = null;
      targetId = "";
      managedChanges = true;
      renderPresetManager("Preset removed. Apply to keep the change.");
      target.focus();
    }, "stacked-danger");
    button(confirmation, "Keep preset", () => {confirmation.hidden = true; removePreset.focus();});

    function renderPresetManager(message = "") {
      const targetPreset = library.find(item => item.id === targetId);
      options(target, [["", "Choose a preset"], ...sortedPresets(library).map(item => [item.id, item.name])],
        targetPreset?.id ?? "");
      target.disabled = !library.length;
      name.value = targetPreset?.name ?? "";
      update.disabled = rename.disabled = removePreset.disabled = !targetPreset;
      confirmation.hidden = true;
      feedback.textContent = message;
    }

    function savePreset(action) {
      const previous = library.find(item => item.id === targetId);
      const updatedName = action === "update" ? previous.name : name.value.trim();
      if (!updatedName || [...updatedName].length > presetNameLimit ||
          /[\p{C}\p{Z}]/u.test(updatedName.replaceAll(" ", ""))) {
        feedback.textContent = "Enter a preset name with 1–" + presetNameLimit + " printable characters.";
        name.focus();
        return;
      }
      if (action !== "update" && library.some(item => (action === "new" || item.id !== previous.id) &&
          nameComparison.compare(item.name, updatedName) === 0)) {
        feedback.textContent = "A preset with this name already exists.";
        name.focus();
        return;
      }
      if (action !== "rename" && !draft.selected.length) {
        feedback.textContent = "Add a display column before saving this preset.";
        search.focus();
        return;
      }

      // Keep legacy settings when only renaming an existing preset.
      const preset = action === "rename" ? {...previous, name: updatedName} : {
        id: action === "new" ? "offline-" + crypto.randomUUID() : previous.id,
        revision: action === "new" ? 1 : previous.revision + 1,
        name: updatedName,
        columns: draft.selected.slice(),
        exclusions: draft.exclusions.slice(),
        view_mode: draft.mode,
      };
      library = action === "new" ? [...library, preset]
        : library.map(item => item.id === preset.id ? preset : item);
      targetId = preset.id;
      if (action !== "rename") draft.active = preset.id;
      managedChanges = true;
      renderPresetManager("Preset ready. Apply to keep the change.");
    }

    const footer = node(editor, "div", null, "stacked-editor-footer");
    button(footer, "Cancel", () => editor.close());
    button(footer, "Apply", () => {
      presets = library;
      const candidates = sortedPresets(presets);
      const preferred = candidates.find(preset => preset.id === draft.active);
      const matches = preset => draft.selected.length &&
        sameSettings(draft, settingsFromPreset(preset, draft.mode));
      const active = preferred && matches(preferred) ? preferred : candidates.find(matches);
      lastPresetId = targetId || active?.id || null;
      notice.textContent = active ? describeOmissions(active, draft) : "";
      editor.close();
      if (commitView(draft, active?.id ?? null) || managedChanges) status("Changes ready to download.");
    }, "stacked-primary");

    renderColumns();
    renderPresetManager();
    editor.showModal();
    mode.focus();
  }

  view.exclusions = trimExclusions(view);
  const initialPreset = presets.find(preset => preset.id === view.active);
  if (initialPreset && sameSettings(view, settingsFromPreset(initialPreset, view.mode))) {
    notice.textContent = describeOmissions(initialPreset, view);
  } else {
    view.active = null;
  }
  renderToolbar();
  rebuildEvents([data.firstSource, data.source].filter(id => id != null));
  renderTable({restoreSelection: true});
}
