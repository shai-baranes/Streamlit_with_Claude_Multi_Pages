// The clock and controls belong to this chart. Streamlit receives visibility changes only.
const flightMaps = new WeakMap();

async function renderTrajectoryMap({data, parentElement, setStateValue}) {
  const root = parentElement.querySelector(".flight-map");
  if (!root) return;
  const plot = root.querySelector(".flight-plot");
  // Load the installed library once per browser, including on disconnected LANs.
  if (!window.Plotly) {
    try {
      await import(new URL(data.plotlyUrl, document.baseURI).href);
    } catch (error) {
      plot.textContent = "Could not load the local map player. " + error.message;
      return;
    }
    if (!root.isConnected) return;
  }
  const previous = flightMaps.get(root);
  if (previous && previous.version === data.version && previous.online === data.online) {
    previous.configure(data, setStateValue);
    return previous.dispose;
  }
  if (previous) previous.dispose();

  const online = data.online;
  const play = root.querySelector('[data-action="play"]');
  const pause = root.querySelector('[data-action="pause"]');
  const slider = root.querySelector('input[type="range"]');
  const elapsed = root.querySelector("output");
  const position = root.querySelector(".flight-position");
  const last = data.route.length - 1;
  slider.max = last;
  let step = 0;
  let timer = null;
  let rendering = false;
  let pending = false;
  let refit = true;
  let zoom = data.zoom;
  let publish = setStateValue;

  // Work in the same plane as the displayed lines. Online tiles use Web Mercator.
  function project(lon, lat) {
    if (!online) return [lon * data.scale, lat];
    const clamped = Math.max(-85.0511, Math.min(85.0511, lat));
    return [lon, Math.asinh(Math.tan(clamped * Math.PI / 180)) * 180 / Math.PI];
  }
  const latitude = y => Math.atan(Math.sinh(y * Math.PI / 180)) * 180 / Math.PI;
  const route = data.route.map(([, lat], index) => project(data.longitudes[index], lat));
  const areas = trajectoryPolygons(route, data.polygons, project);
  const labels = data.route.map(([seconds]) => seconds.toFixed(3) + " s");
  const trace = {type: online ? "scattermap" : "scatter", mode: "lines", hoverinfo: "skip",
                 showlegend: false};
  function coordinates(points) {
    const x = points.map(point => point?.[0] ?? null);
    const y = points.map(point => point?.[1] ?? null);
    return online ? {lon: x, lat: y.map(value => value === null ? null : latitude(value))} : {x, y};
  }

  let revision = 0;
  function fit() {
    let west = Infinity, east = -Infinity, north = -Infinity, south = Infinity;
    function include(points) {
      for (const [x, y] of points) {
        west = Math.min(west, x);
        east = Math.max(east, x);
        south = Math.min(south, y);
        north = Math.max(north, y);
      }
    }
    include(route);
    for (const area of areas) if (area.visible) include(area.ring);
    const x = (east + west) / 2, y = (north + south) / 2;
    const factor = 2 ** ((zoom - 9) / 2);
    revision++;
    if (online) {
      const extent = Math.max(1.6 * (east - west) / Math.max(plot.clientWidth - 20, 1),
                              1.35 * (north - south) / (plot.clientHeight - 20), 0.02 / 340);
      const level = Math.log2(360 * factor / (512 * extent));
      return {map: {style: "open-street-map", center: {lon: x, lat: latitude(y)},
                    zoom: Math.max(0, Math.min(18, level)), uirevision: revision}};
    }
    const dx = Math.max(1.6 * (east - west), 0.2) / (2 * factor);
    const dy = Math.max(1.35 * (north - south), 0.2) / (2 * factor);
    return {...data.layout,
      xaxis: {...data.layout.xaxis, range: [x - dx, x + dx]},
      yaxis: {...data.layout.yaxis, range: [y - dy, y + dy]},
    };
  }

  function pixelsPerUnit() {
    const layout = plot._fullLayout;
    if (online) return 512 * 2 ** (layout?.map.zoom ?? view.map.zoom) / 360;
    return Math.abs(layout?.xaxis._m) || plot.clientHeight / (view.yaxis.range[1] - view.yaxis.range[0]);
  }

  const polygons = areas.map((area, index) => ({
    uid: "zone" + index,
    ...trace, ...coordinates(area.ring), fill: "toself",
    fillcolor: "rgba(" + area.color.slice(1).match(/../g).map(part => parseInt(part, 16)).join(",") + ",0.17)",
    line: {color: area.color, width: 2.5},
  }));
  const full = {...trace, uid: "full", ...coordinates(route), line: {color: "#888e96", width: 4}};
  let view;
  function draw() {
    // Coalesce seeks and refits during a slow tile redraw without starting a second timer.
    if (flightMaps.get(root) !== player) return;
    if (rendering) {
      pending = true;
      return;
    }
    rendering = true;
    const reset = refit;
    refit = false;
    if (reset) view = fit();
    const [seconds, lat, lon] = data.route[step];
    const details = "Seconds elapsed: " + seconds.toFixed(3) + " s · Lat " + lat.toFixed(5)
                    + " · Lon " + lon.toFixed(5);
    slider.value = step;
    slider.setAttribute("aria-valuetext", labels[step]);
    elapsed.textContent = labels[step] + " · " + (step + 1) + " / " + route.length;
    position.textContent = details;
    const marks = crossingSegments(route, areas, step, 10 / pixelsPerUnit());
    const lines = (segments, color, kind) => ({
      ...trace, uid: kind, ...coordinates(segments.flatMap(line => [...line, null])),
      ...(online ? {below: ""} : {}),
      line: {width: 6, color},
    });
    const traces = [
      ...polygons.filter((_, i) => areas[i].visible),
      full,
      {...trace, uid: "traveled", ...coordinates(route.slice(0, step + 1)), line: {color: "#1976D2", width: 5}},
      // MapLibre places newly created line layers below existing traces by default.
      // Mount each highlight on top when its first crossing becomes visible.
      ...(marks.entry.length ? [lines(marks.entry, "#15803d", "entry")] : []),
      ...(marks.exit.length ? [lines(marks.exit, "#d32f2f", "exit")] : []),
      {...coordinates([route[step]]), uid: "current", type: trace.type, mode: "markers+text", showlegend: false,
       marker: {size: data.markerSize, color: "#0D47A1"}, text: [labels[step]],
       textposition: "top right", hovertemplate: details + "<extra></extra>"},
    ];
    const layout = {...view, uirevision: revision, autosize: true, showlegend: false,
                    margin: {l: 10, r: 10, b: 10, t: 10}, paper_bgcolor: "#f5f7fa"};
    Plotly.react(plot, traces, layout, {scrollZoom: true, responsive: true, displaylogo: false})
      .then(() => {
        if (reset && !pending && areas.some(area => area.visible)) pending = true;
      })
      .catch(error => {
        stop();
        position.textContent = "Map rendering failed. " + error.message;
      })
      .finally(() => {
        rendering = false;
        if (pending && root.isConnected) {
          pending = false;
          draw();
        }
      });
  }

  function stop() {
    clearInterval(timer);
    timer = null;
    play.disabled = !last;
    pause.disabled = true;
  }
  function start() {
    if (!last || timer !== null) return;
    if (step === last) {
      step = 0;
      draw();
    }
    play.disabled = true;
    pause.disabled = false;
    timer = setInterval(() => {
      step++;
      draw();
      if (step === last) stop();
    }, data.frameDuration);
  }
  play.onclick = start;
  pause.onclick = stop;
  slider.oninput = () => {
    stop();
    step = slider.valueAsNumber;
    draw();
  };

  polygonControls(root.querySelector(".trajectory-polygons"), areas, () => {
    zoom = 9;
    refit = true;
    draw();
    publish("selection", {version: data.version, visible: areas.map(area => area.visible)});
  });
  const player = {
    version: data.version, online,
    configure(next, update) {
      publish = update;
      if (next.zoom !== zoom) refit = true;
      zoom = next.zoom;
      data.markerSize = next.markerSize;
      if (data.frameDuration !== next.frameDuration) {
        data.frameDuration = next.frameDuration;
        if (timer !== null) {
          stop();
          start();
        }
      }
      if (refit || !plot._fullLayout || plot.data.at(-1).marker.size !== data.markerSize) draw();
    },
    dispose() {
      if (flightMaps.get(root) !== player) return;
      stop();
      flightMaps.delete(root);
      if (plot._fullLayout) Plotly.purge(plot);
    },
  };
  flightMaps.set(root, player);
  stop();
  draw();
  plot.on("plotly_relayout", changes => {
    if (!rendering && (changes["xaxis.range[0]"] !== undefined || changes["map.zoom"] !== undefined)) draw();
  });
  return player.dispose;
}
