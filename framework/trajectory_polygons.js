// Work in the player's projected coordinates, including its choice of world copy.
// Distance along the polyline gives each pass its own mark even on a return leg.
function trajectoryPolygons(route, polygons, project) {
  const distance = [0];
  for (let i = 1; i < route.length; i++) {
    const [x, y] = route[i];
    distance.push(distance[i - 1] + Math.hypot(x - route[i - 1][0], y - route[i - 1][1]));
  }
  return polygons.map(polygon => {
    const ring = polygon.points.map(([lon, lat]) => project(lon, lat));
    // Hidden polygons can stay unused throughout the session. Compute only on first use.
    let crossings;
    return {
      ...polygon, ring, distance,
      get crossings() {
        return crossings ??= polygonCrossings(route, ring, distance);
      },
    };
  });
}

function polygonCrossings(route, ring, distance) {
  const epsilon = 1e-10;
  const crossings = [];

  // Return null on the boundary. A touch or a run along an edge counts only
  // when the path on either side actually switches between inside and outside.
  function inside(x, y) {
    let result = false;
    for (let i = 1; i < ring.length; i++) {
      const [ax, ay] = ring[i - 1];
      const [bx, by] = ring[i];
      const dx = bx - ax, dy = by - ay;
      const side = (x - ax) * dy - (y - ay) * dx;
      if (Math.abs(side) <= epsilon * (Math.abs(dx) + Math.abs(dy)) &&
          x >= Math.min(ax, bx) - epsilon && x <= Math.max(ax, bx) + epsilon &&
          y >= Math.min(ay, by) - epsilon && y <= Math.max(ay, by) + epsilon) return null;
      if ((ay > y) !== (by > y) && (side < 0) === (dy > 0)) result = !result;
    }
    return result;
  }

  let previous = null;
  let previousEnd = 0;
  for (let i = 1; i < route.length; i++) {
    const length = distance[i] - distance[i - 1];
    if (length <= epsilon) continue;
    const [x, y] = route[i - 1];
    const dx = (route[i][0] - x) / length;
    const dy = (route[i][1] - y) / length;

    // Split the leg at every boundary, including vertices and collinear edges.
    // Comparing only the two endpoints misses a complete pass through a small area.
    const cuts = [length];
    for (let j = 1; j < ring.length; j++) {
      const [ax, ay] = ring[j - 1];
      const [bx, by] = ring[j];
      const a = (ax - x) * dy - (ay - y) * dx;
      const b = (bx - x) * dy - (by - y) * dx;
      const along = (ax - x) * dx + (ay - y) * dy;
      if (Math.abs(a) <= epsilon) {
        if (along > 0 && along < length) cuts.push(along);
      } else if ((a > 0) !== (b > 0) && Math.abs(b) > epsilon) {
        const cut = along + a / (a - b) * ((bx - ax) * dx + (by - ay) * dy);
        if (cut > 0 && cut < length) cuts.push(cut);
      }
    }
    cuts.sort((a, b) => a - b);
    let start = 0;
    for (const end of cuts) {
      if (end - start <= epsilon) continue;
      const middle = (start + end) / 2;
      const interior = inside(x + middle * dx, y + middle * dy);
      if (interior !== null) {
        if (previous !== null && previous !== interior) {
          crossings.push({
            offset: interior ? distance[i - 1] + start : previousEnd,
            kind: interior ? "entry" : "exit",
          });
        }
        previous = interior;
        previousEnd = distance[i - 1] + end;
      }
      start = end;
    }
  }
  return crossings;
}

function crossingSegments(route, areas, step, halfLength) {
  const visible = areas.filter(area => area.visible);
  const segments = {entry: [], exit: []};
  if (!visible.length || !step || halfLength <= 0) return segments;
  const distance = visible[0].distance;
  // Adjacent polygons may share a border. Paint the approach red on exit
  // and the departure green on entry when both occur at the same location.
  const marks = [];
  for (const event of visible.flatMap(area => area.crossings).sort((a, b) => a.offset - b.offset)) {
    const prior = marks.at(-1);
    if (prior && event.offset - prior.offset < 1e-10) prior[event.kind] = true;
    else marks.push({offset: event.offset, [event.kind]: true});
  }

  // Walk the displayed route once, preserving turns within each highlighted section.
  let leg = 1;
  function at(offset) {
    while (leg < step && distance[leg] < offset) leg++;
    const length = distance[leg] - distance[leg - 1];
    if (!length) return route[leg];
    const fraction = (offset - distance[leg - 1]) / length;
    return route[leg - 1].map((value, axis) => value + fraction * (route[leg][axis] - value));
  }

  for (let i = 0; i < marks.length && marks[i].offset <= distance[step]; i++) {
    const {offset: mark, entry, exit} = marks[i];
    // Reserve a little blue between two nearby crossings, even within one frame.
    const before = i ? (mark - marks[i - 1].offset) * 0.4 : Infinity;
    const after = i + 1 < marks.length ? (marks[i + 1].offset - mark) * 0.4 : Infinity;
    const radius = Math.min(halfLength, before, after);
    const start = Math.max(0, mark - radius);
    const end = Math.min(distance[step], mark + radius);
    function add(kind, from, to) {
      if (to <= from) return;
      const points = [at(from)];
      while (leg < step && distance[leg] < to) points.push(route[leg++]);
      points.push(at(to));
      segments[kind].push(points);
    }
    if (exit) add("exit", start, entry ? mark : end);
    if (entry) add("entry", exit ? mark : start, end);
  }
  return segments;
}
