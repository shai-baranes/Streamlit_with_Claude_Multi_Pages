"""Exercise the crossing code shared by both 2D players without a map service."""
from pathlib import Path
import shutil
import subprocess

import pytest


@pytest.mark.skipif(shutil.which("node") is None, reason="JavaScript runtime unavailable")
def test_flight_polygon_crossings():
    source = Path(__file__).parents[1] / "framework" / "trajectory_polygons.js"
    script = source.read_text(encoding="utf-8") + """
    const assert = require("node:assert/strict");
    const box = [[0,0], [2,0], [2,2], [0,2], [0,0]];
    const identity = (x, y) => [x, y];
    function areas(route, ...rings) {
      return trajectoryPolygons(route, rings.map(points => ({points, visible:true})), identity);
    }
    const marks = route => areas(route, box)[0].crossings.map(event => event.offset);
    const route = [[-1,1], [3,1]];
    assert.deepEqual(marks(route), [1,3]);                   // Both between frames.
    assert.deepEqual(marks([[1,1],[3,1]]), [1]);           // Starts inside.
    assert.deepEqual(marks([[0,1],[1,1],[2,1]]), []);     // No side change.
    assert.deepEqual(marks([[1,1]]), []);
    assert.deepEqual(marks([[-1,1],[0,1],[0,1],[1,1],[0,1],[-1,1]]), [1,3]);
    assert.deepEqual(marks([[-1,1],[1,-1]]), []);         // Tangent at a corner.
    assert.deepEqual(marks([[-1,0],[3,0]]), []);          // Follows an edge.
    assert.deepEqual(marks([[-1,0],[1,0],[1,1]]), [2]);
    assert.deepEqual(marks([[1,1],[1,0],[2,0],[3,0]]), [1]);
    assert.deepEqual(marks([[-1,-1],[1,1],[3,3]]).map(d => Math.round(d * d)), [2,18]);
    const concave = [[0,0],[1,0],[1,2],[2,2],[2,0],[3,0],[3,3],[0,3],[0,0]];
    assert.deepEqual(areas([[-1,1],[4,1]], concave)[0].crossings.map(e => e.offset), [1,2,3,4]);

    // A second area partially overlaps the first, sharing the exit point.
    const other = [[1,0],[2,0],[2,2],[1,2],[1,0]];
    const zones = areas(route, box, other);
    assert.deepEqual(zones[0].crossings.map(event => event.kind), ["entry", "exit"]);
    assert.equal(areas([[1,1],[3,1]], box)[0].crossings[0].kind, "exit");
    const adjacent = [[2,0],[4,0],[4,2],[2,2],[2,0]];
    const shared = crossingSegments(route, areas(route, box, adjacent), 1, 0.25);
    assert.deepEqual(shared.exit, [[[1.75,1],[2,1]]]);
    assert.deepEqual(shared.entry, [[[-0.25,1],[0.25,1]], [[2,1],[2.25,1]]]);
    const highlights = step => {
      const {entry, exit} = crossingSegments(route, zones, step, 1);
      return [...entry, ...exit];
    };
    assert.deepEqual(highlights(0), []);
    assert.equal(highlights(1).length, 3);
    assert.ok(highlights(1)[0].at(-1)[0] < highlights(1)[1][0][0]);
    zones[1].visible = false;
    assert.equal(highlights(1).length, 2);
    zones[0].visible = false;
    assert.deepEqual(highlights(1), []);
    zones[0].visible = true;
    assert.equal(highlights(1).length, 2);

    // Clip the mark to the moving point and follow a bend across playback frames.
    const bent = [[-1,1],[-0.125,1],[0,1],[0.125,1],[0.125,1.5]];
    const current = areas(bent, box);
    const draw = step => crossingSegments(bent, current, step, 0.25).entry;
    assert.deepEqual(draw(1), []);
    assert.deepEqual(draw(2), [[[-0.25,1],[-0.125,1],[0,1]]]);
    assert.deepEqual(draw(4), [[[-0.25,1],[-0.125,1],[0,1],[0.125,1],[0.125,1.125]]]);
    assert.deepEqual(draw(1), []);

    const dateLine = [[179,3],[181,3]];
    const shifted = [[179.5,2],[180.5,2],[180.5,4],[179.5,4],[179.5,2]];
    assert.deepEqual(areas(dateLine, shifted)[0].crossings.map(e => e.offset), [0.5,1.5]);
    """
    subprocess.run(["node", "-"], input=script, text=True, check=True)
