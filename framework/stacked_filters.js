class StackedChecklist {
  init(params) {
    this.params = params;
    this.column = params.column.getColId();
    this.receive = () => {
      const reply = params.api.getGridOption("context")?.stackedChoices;
      if (reply) this.show(JSON.parse(reply));
    };
    params.api.addEventListener("componentStateChanged", this.receive);
    this.create(this.column, request => {
      params.api.dispatchEvent({type: "filterModified", checklist: request});
    }, () => params.api.hideColumnFilter(), params.stackedFloat, params.stackedList, params.stackedComparison);
  }

  getGui() { return this.panel; }
  refresh() { return true; }
  isFilterActive() { return false; }
  doesFilterPass() { return true; }
  getModel() { return null; }
  setModel() {}
  afterGuiAttached() { this.open(); }
  afterGuiDetached() {
    clearTimeout(this.timer);
    this.id = null;
  }
  destroy() {
    clearTimeout(this.timer);
    this.params?.api.removeEventListener("componentStateChanged", this.receive);
  }

  create(column, send, close, floating, checklist, rule) {
    this.column = column;
    this.send = send;
    this.close = close;
    this.panel = document.createElement("div");
    this.panel.style.cssText = "width:260px;max-width:90vw;padding:12px;box-sizing:border-box;font:13px system-ui;text-align:left;";
    const make = (parent, tag, text) => {
      const item = document.createElement(tag);
      if (text != null) item.textContent = text;
      parent.append(item);
      return item;
    };
    const button = (parent, label, action) => {
      const control = make(parent, "button", label);
      control.type = "button";
      control.style.cssText = "cursor:pointer;border:1px solid #94a3b8;border-radius:5px;padding:5px 9px;font:inherit;color:inherit;background:transparent;";
      control.onclick = action;
      return control;
    };
    make(this.panel, "strong", column).style.overflowWrap = "anywhere";
    if (floating) {
      const operator = this.operator = make(this.panel, "select");
      operator.setAttribute("aria-label", "Filter type");
      if (checklist) make(operator, "option", "Select values").value = "";
      make(operator, "option", "Greater than (>)").value = "gt";
      make(operator, "option", "Less than (<)").value = "lt";
      const number = this.number = make(this.panel, "input");
      number.type = "number";
      number.step = "any";
      number.required = true;
      number.placeholder = "Enter a number";
      number.setAttribute("aria-label", "Threshold");
      const style = "width:100%;box-sizing:border-box;margin-top:8px;padding:6px;border:1px solid #94a3b8;border-radius:4px;";
      operator.style.cssText = number.style.cssText = style;
      number.oninput = () => this.validateThreshold();
      number.onkeydown = event => {
        if (event.key === "Enter") this.apply.click();
      };
      operator.onchange = () => this.switchMode();
      this.comparison = rule;
    }
    const checklistPanel = this.checklistPanel = make(this.panel, "div");
    const search = this.search = make(checklistPanel, "input");
    search.type = "search";
    search.placeholder = "Search values";
    search.setAttribute("aria-label", "Search values");
    search.style.cssText = "display:block;width:100%;box-sizing:border-box;margin:8px 0;padding:6px;border:1px solid #94a3b8;border-radius:4px;";
    const check = (parent, label, toggle) => {
      const line = make(parent, "label");
      line.style.cssText = "display:flex;align-items:center;gap:7px;padding:4px 0;cursor:pointer;overflow-wrap:anywhere;";
      const input = make(line, "input");
      input.type = "checkbox";
      input.style.margin = "0";
      make(line, "span", label);
      input.onchange = () => toggle(input.checked);
      return input;
    };
    this.all = check(checklistPanel, "Select all", checked => {
      this.defaultChecked = checked;
      this.exceptions.clear();
      this.render();
    });
    this.list = make(checklistPanel, "div");
    this.list.style.cssText = "max-height:144px;overflow:auto;border-block:1px solid #cbd5e1;margin:4px 0;padding:4px 0;";
    this.render = () => {
      this.all.checked = this.defaultChecked;
      this.all.indeterminate = this.exceptions.size > 0;
      this.list.replaceChildren();
      if (!this.values.length) make(this.list, "span", "No matching values");
      for (const value of this.values) {
        const box = check(this.list, value === null ? "(Blank)" : String(value), checked => {
          if (checked === this.defaultChecked) this.exceptions.delete(value);
          else this.exceptions.add(value);
          this.all.indeterminate = this.exceptions.size > 0;
        });
        box.checked = this.defaultChecked !== this.exceptions.has(value);
      }
    };
    const pages = make(checklistPanel, "div");
    pages.style.cssText = "display:flex;justify-content:space-between;align-items:center;";
    this.back = button(pages, "Previous", () => this.load(this.offset - 100));
    this.page = make(pages, "span");
    this.next = button(pages, "Next", () => this.load(this.offset + 100));
    this.pages = pages;
    const footer = make(this.panel, "div");
    footer.style.cssText = "display:flex;gap:6px;margin-top:10px;justify-content:flex-end;";
    const commit = rule => {
      this.close();
      this.send({column, rule});
    };
    button(footer, "Clear", () => commit(null)).style.marginRight = "auto";
    button(footer, "Cancel", close);
    this.apply = button(footer, "Apply", () => {
      if (this.operator?.value) {
        commit({operator: this.operator.value, threshold: this.number.valueAsNumber});
      } else {
        commit(this.defaultChecked && !this.exceptions.size ? null :
          {all: this.defaultChecked, values: [...this.exceptions]});
      }
    });
    this.apply.style.cssText += "background:#1d4ed8;color:white;border-color:#1d4ed8;";
    search.oninput = () => {
      this.apply.disabled = true;
      clearTimeout(this.timer);
      this.timer = setTimeout(() => this.load(0), 250);
    };
    search.onkeydown = event => {
      if (event.key === "Enter") {
        clearTimeout(this.timer);
        this.load(0);
      }
    };
  }

  open() {
    clearTimeout(this.timer);
    this.search.value = "";
    this.exceptions = null;
    if (this.operator) {
      this.operator.selectedIndex = 0;
      if (this.comparison?.operator) this.operator.value = this.comparison.operator;
      this.number.value = this.comparison?.threshold ?? "";
    }
    this.switchMode();
  }

  validateThreshold() {
    this.apply.disabled = !Number.isFinite(this.number.valueAsNumber);
  }

  switchMode() {
    clearTimeout(this.timer);
    this.id = null;
    this.checklistPanel.hidden = Boolean(this.operator?.value);
    if (this.number) this.number.hidden = !this.checklistPanel.hidden;
    if (this.checklistPanel.hidden) {
      this.validateThreshold();
      this.number.focus();
    } else {
      this.load(0);
      this.search.focus();
    }
  }

  load(offset) {
    this.offset = offset;
    this.id = String(Date.now()) + "-" + Math.random();
    this.list.textContent = "Loading values…";
    this.apply.disabled = this.all.disabled = true;
    this.pages.style.display = "none";
    this.send({column: this.column, id: this.id, query: this.search.value, offset});
  }

  show({id, values, more, rule}) {
    if (id !== this.id) return;
    const opening = !this.exceptions;
    if (opening) {
      this.defaultChecked = rule?.all ?? true;
      this.exceptions = new Set(rule?.values);
    }
    this.values = values;
    this.apply.disabled = this.all.disabled = false;
    this.pages.style.display = this.offset || more ? "flex" : "none";
    this.page.textContent = "Page " + (1 + this.offset / 100);
    this.back.disabled = !this.offset;
    this.next.disabled = !more;
    this.render();
    this.list.scrollTop = 0;
    // Focus after Streamlit updates the grid options with the first page of values.
    if (opening && this.panel.isConnected) this.search.focus();
  }
}
