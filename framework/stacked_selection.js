// Both renderers keep picks in click order, including rows on other pages.
function stackedSelection(picks, row, event) {
  if (event.ctrlKey || event.metaKey) {
    if (picks.includes(row)) return picks.filter(other => other !== row);
    if (picks.length === 1) return [picks[0], row];
  }
  return [row];
}
