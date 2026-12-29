// The live map and downloaded reports use the same labeled visibility switches.
function polygonControls(container, areas, onChange) {
  container.replaceChildren();
  if (!areas.length) return;

  const title = document.createElement("strong");
  title.textContent = "Polygons";
  container.append(title);
  for (const area of areas) {
    const label = document.createElement("label");
    const input = document.createElement("input");
    input.type = "checkbox";
    input.setAttribute("role", "switch");
    input.checked = area.visible;
    input.onchange = () => {
      area.visible = input.checked;
      onChange();
    };
    const swatch = document.createElement("span");
    swatch.setAttribute("aria-hidden", "true");
    swatch.style.borderColor = area.color;
    swatch.style.backgroundColor = area.color + "2b";
    label.append(input, swatch, document.createTextNode(area.name));
    container.append(label);
  }
  const legend = document.createElement("div");
  legend.className = "trajectory-crossing-key";
  for (const [name, color] of [["Entry", "#15803d"], ["Exit", "#d32f2f"]]) {
    const item = document.createElement("span");
    item.style.borderColor = color;
    item.textContent = name;
    legend.append(item);
  }
  container.append(legend);
}
