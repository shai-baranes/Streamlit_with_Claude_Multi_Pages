"""A browser-side Plotly flight player with session-persisted controls and camera."""

import json

import pandas as pd
import streamlit as st

from framework.state import current_html_export
from framework.trajectory import (
    SECONDARY_TRAJECTORY_COLUMNS,
    TRAJECTORY_COLUMNS,
    MOTION_COLUMNS,
    trajectory_separation_meters,
)


DEFAULT_CAMERA = {"eye": {"x": 1.55, "y": -1.65, "z": 1.1}}
DEFAULT_FPS = 5
DEFAULT_MAX_DISTANCE_METERS = 2000
TRAJECTORY_COMPONENT_KEY = "trajectory_3d_component"

# Share the installed bundle with the other app-owned v2 chart.
from framework.plotly_assets import PLOTLY_SOURCE as _PLOTLY_SOURCE

_PLAYER_JS = r"""

const trajectoryPlayers = new WeakMap()

async function renderFlightPlayer({data, parentElement, setStateValue, setTriggerValue}) {
  const plot = parentElement.querySelector("#trajectory-plot")
  if (!plot) return

  let player = trajectoryPlayers.get(parentElement)
  if (!player) {
    player = {
      state: {...data.initialState}, timer: null, cameraTimer: null,
      rendering: false, setStateValue,
    }
    trajectoryPlayers.set(parentElement, player)
  } else {
    // A remount receives the last state saved by this browser session.
    if (!data.exporting || player.datasetIdentity !== data.datasetIdentity) {
      player.state = {...player.state, ...data.initialState}
    }
    player.setStateValue = setStateValue
  }

  player.datasetIdentity = data.datasetIdentity
  const rows = data.rows
  const hasSecondary = data.hasSecondary
  const warnings = parentElement.querySelector("#trajectory-skipped")
  warnings.hidden = !data.skipped?.length
  warnings.querySelector("ul").replaceChildren(...(data.skipped || []).map(reason => {
    const item = document.createElement("li")
    item.textContent = reason
    return item
  }))
  const palette = ["#b42318", "#006b52", "#9d174d", "#92400e", "#155e75", "#3f6212"]
  const events = (data.events || []).map((event, index) => ({
    ...event, color: palette[index % palette.length],
    // Stagger consecutive labels for aircraft flying close together.
    offset: -52 - 76 * (index % 3),
    // Plotly interprets annotation text as markup, including text derived from CSV cells.
    text: event.text.replaceAll("&", "&amp;").replaceAll("<", "&lt;").replaceAll(">", "&gt;"),
  }))
  const lastIndex = Math.max(0, rows.length - 1)
  player.state.index = Math.min(Math.max(Math.trunc(Number(player.state.index) || 0), 0), lastIndex)
  player.state.fps = Math.min(Math.max(Number(player.state.fps) || 5, 1), 10)
  player.state.maxDistance = Math.max(Number(player.state.maxDistance) || 2000, 100)
  player.state.showRoute1 = player.state.showRoute1 !== false
  player.state.showRoute2 = player.state.showRoute2 !== false
  // Ocean participates in the same visibility guard only when the backend supplied it.
  player.state.showOcean = data.ocean ? player.state.showOcean !== false : false
  player.state.dragMode = player.state.dragMode === false ? false : (player.state.dragMode || "orbit")
  player.state.camera = player.state.camera || data.defaultCamera

  const status = parentElement.querySelector("#trajectory-status")
  const elapsed = parentElement.querySelector("#trajectory-elapsed")
  const altitude = parentElement.querySelector("#trajectory-altitude")
  const position = parentElement.querySelector("#trajectory-position")
  const frame = parentElement.querySelector("#trajectory-frame")
  // const projected = parentElement.querySelector("#trajectory-projected")
  const actual = parentElement.querySelector("#trajectory-actual")
  const acceleration = parentElement.querySelector("#trajectory-acceleration")
  const accelerationG = parentElement.querySelector("#trajectory-acceleration-g")
  const standardGravity = 9.80665 // m/s² per g
  const gravityFormat = new Intl.NumberFormat("en-US", {
    minimumFractionDigits: 2, maximumFractionDigits: 2
  })
  const velocityFormat = new Intl.NumberFormat("en-US", {
    minimumFractionDigits: 1, maximumFractionDigits: 1
  })
  const formatVelocity = value => Number.isFinite(value) ? velocityFormat.format(value) + " m/s" : "—"
  const progress = parentElement.querySelector("#trajectory-progress")
  const progressText = parentElement.querySelector("#trajectory-progress-text")
  const fps = parentElement.querySelector("#trajectory-fps")
  const distanceControl = parentElement.querySelector("#trajectory-distance-control")
  const maxDistance = parentElement.querySelector("#trajectory-max-distance")
  const maxDistanceValue = parentElement.querySelector("#trajectory-max-distance-value")
  const distanceWarning = parentElement.querySelector("#trajectory-distance-warning")
  const route1Toggle = parentElement.querySelector("#trajectory-route-1")
  const route2Toggle = parentElement.querySelector("#trajectory-route-2")
  const route2Label = parentElement.querySelector("#trajectory-route-2-label")
  const oceanToggle = parentElement.querySelector("#trajectory-ocean")
  const oceanLabel = parentElement.querySelector("#trajectory-ocean-label")
  const playButton = parentElement.querySelector("#trajectory-play")
  const pauseButton = parentElement.querySelector("#trajectory-pause")
  const resetButton = parentElement.querySelector("#trajectory-reset")

  function saveState() {
    // Clone the object so Streamlit receives a new serializable state value.
    player.setStateValue?.("simulation", JSON.parse(JSON.stringify(player.state)))
  }

  function scheduleStateSave(delay = 100) {
    // Let local controls paint first; immediate component synchronization can race fast clicks.
    clearTimeout(player.stateTimer)
    player.stateTimer = setTimeout(saveState, delay)
  }

  function renderMetrics() {
    const current = rows[player.state.index]
    const ratio = lastIndex ? player.state.index / lastIndex : 0
    status.textContent = player.state.status[0].toUpperCase() + player.state.status.slice(1)
    const elapsedText = `${current["Seconds elapsed"].toFixed(3)} s`
    elapsed.textContent = elapsedText
    altitude.textContent = `${Math.round(current.M_POS_ALT).toLocaleString()} m`
    // projected.textContent = formatVelocity(current.projected_mps)
    actual.textContent = formatVelocity(current.actual_mps)
    const rate = current.acceleration_mps2
    if (Number.isFinite(rate)) {
      // Convert before rounding and suppress negative zero at each display precision.
      const g = rate / standardGravity
      acceleration.textContent = velocityFormat.format(Math.abs(rate) < 0.05 ? 0 : rate) + " m/s²"
      accelerationG.textContent = gravityFormat.format(Math.abs(g) < 0.005 ? 0 : g) + " g"
    } else {
      acceleration.textContent = "—"
      accelerationG.textContent = "—"
    }
    position.textContent = `${current.M_POS_LAT.toFixed(4)}, ${current.M_POS_LONG.toFixed(4)}`
    frame.textContent = `${(player.state.index + 1).toLocaleString()} / ${rows.length.toLocaleString()}`
    progress.max = String(lastIndex)
    progress.value = String(player.state.index)
    progressText.textContent = `Trajectory progress: ${(ratio * 100).toFixed(1)}% (${elapsedText} elapsed)`
    fps.value = String(player.state.fps)
    distanceControl.hidden = !hasSecondary
    if (hasSecondary) {
      const observedMaximum = Math.max(...rows.map(row => row.distance_m || 0))
      const sliderMaximum = Math.max(5000, Math.ceil(observedMaximum / 500) * 500)
      player.state.maxDistance = Math.min(player.state.maxDistance, sliderMaximum)
      maxDistance.max = String(sliderMaximum)
      maxDistance.value = String(player.state.maxDistance)
      maxDistanceValue.textContent = `${Math.round(player.state.maxDistance).toLocaleString()} m`
      const exceeded = player.state.showRoute1 && player.state.showRoute2 && current.distance_m > player.state.maxDistance
      distanceWarning.hidden = !exceeded
      distanceWarning.textContent = exceeded
        ? `Distance warning active: ${Math.round(current.distance_m).toLocaleString()} m`
        : ""
    }
    const playing = player.state.status === "playing"
    const paused = player.state.status === "paused"
    route1Toggle.checked = player.state.showRoute1
    route2Toggle.checked = player.state.showRoute2
    route2Label.hidden = !hasSecondary
    oceanToggle.checked = player.state.showOcean
    oceanLabel.hidden = !data.ocean
    // Separate controls keep both actions immediately available during Plotly updates.
    playButton.classList.toggle("is-active", playing)
    pauseButton.classList.toggle("is-active", paused)
    playButton.setAttribute("aria-pressed", String(playing))
    pauseButton.setAttribute("aria-pressed", String(paused))
  }

  function visibleAnnotations() {
    const labels = []
    for (const event of events) {
      // The backend found the first frame at or after the event using full precision.
      if (event.frame > player.state.index) continue
      if (!(event.trajectory === "MMC" ? player.state.showRoute1 : player.state.showRoute2)) continue
      // Keep the vertical leader attached to the 3D point through camera changes.
      labels.push({
        x: event.x, y: event.y, z: event.z, text: event.text,
        showarrow: true, ax: 0, ay: event.offset, arrowhead: 0, arrowwidth: 3,
        arrowcolor: event.color, bgcolor: event.color, borderpad: 4, bordercolor: "#ffffff",
        font: {size: 12, color: "#ffffff"}, captureevents: false,
      })
    }
    return labels
  }

  async function renderPlot() {
    const achieved = rows.slice(0, player.state.index + 1)
    const current = rows[player.state.index]
    const traces = []
    if (data.ocean && player.state.showOcean) {
      // Two triangles share a diagonal and stay at sea level throughout playback.
      traces.push({
        type: "mesh3d", name: "Ocean", showlegend: true,
        x: data.ocean.M_POS_LONG, y: data.ocean.M_POS_LAT, z: data.ocean.altitude_km,
        i: [0, 0], j: [1, 2], k: [2, 3],
        color: "#87CEEB", opacity: 0.55, flatshading: true,
        lighting: {ambient: 1, diffuse: 0, specular: 0},
        hovertemplate: "Longitude=%{x:.5f}<br>Latitude=%{y:.5f}<br>Sea level (0 m)<extra></extra>",
      })
    }
    if (player.state.showRoute1) {
      traces.push({
        type: "scatter3d", mode: "lines", name: "Complete route 1",
        x: rows.map(row => row.M_POS_LONG), y: rows.map(row => row.M_POS_LAT),
        z: rows.map(row => row.M_POS_ALT / 1000),
        line: {color: "rgba(120, 130, 145, 0.55)", width: 4}, hoverinfo: "skip",
      }, {
        type: "scatter3d", mode: "lines", name: "Traveled route 1",
        x: achieved.map(row => row.M_POS_LONG), y: achieved.map(row => row.M_POS_LAT),
        z: achieved.map(row => row.M_POS_ALT / 1000),
        customdata: achieved.map(row => [row.M_POS_ALT]),
        line: {color: "#2563eb", width: 7},
        hovertemplate: "Longitude=%{x:.5f}<br>Latitude=%{y:.5f}<br>M_POS_ALT=%{customdata[0]:,.0f} m<extra></extra>",
      }, {
        type: "scatter3d", mode: "markers", showlegend: false, hoverinfo: "skip",
        x: [current.M_POS_LONG], y: [current.M_POS_LAT], z: [current.M_POS_ALT / 1000],
        marker: {color: "rgba(220, 38, 38, 0.20)", size: 14},
      }, {
        type: "scatter3d", mode: "markers+text", name: "Flight object 1",
        x: [current.M_POS_LONG], y: [current.M_POS_LAT], z: [current.M_POS_ALT / 1000],
        marker: {color: "#dc2626", size: 8, symbol: "diamond", line: {color: "#ffffff", width: 2}},
        text: ["✈"], textfont: {color: "#991b1b", size: 16}, textposition: "top center",
        customdata: [[current["Seconds elapsed"], current.M_POS_ALT]],
        hovertemplate: "Seconds elapsed=%{customdata[0]:.3f}<br>Longitude=%{x:.5f}<br>Latitude=%{y:.5f}<br>M_POS_ALT=%{customdata[1]:,.0f} m<extra></extra>",
      })
    }
    if (hasSecondary && player.state.showRoute2) {
      // The second aircraft uses the same frame index and elapsed time as route 1.
      traces.push(
        {
          type: "scatter3d", mode: "lines", name: "Complete route 2",
          x: rows.map(row => row.smc_pos_lon), y: rows.map(row => row.smc_pos_lat),
          z: rows.map(row => row.smc_pos_alt / 1000),
          line: {color: "rgba(168, 85, 247, 0.38)", width: 4}, hoverinfo: "skip",
        },
        {
          type: "scatter3d", mode: "lines", name: "Traveled route 2",
          x: achieved.map(row => row.smc_pos_lon), y: achieved.map(row => row.smc_pos_lat),
          z: achieved.map(row => row.smc_pos_alt / 1000),
          customdata: achieved.map(row => [row.smc_pos_alt]),
          line: {color: "#7c3aed", width: 7},
          hovertemplate: "Longitude=%{x:.5f}<br>Latitude=%{y:.5f}<br>M_POS_ALT=%{customdata[0]:,.0f} m<extra></extra>",
        },
        {
          type: "scatter3d", mode: "markers", showlegend: false, hoverinfo: "skip",
          x: [current.smc_pos_lon], y: [current.smc_pos_lat], z: [current.smc_pos_alt / 1000],
          marker: {color: "rgba(245, 158, 11, 0.20)", size: 14},
        },
        {
          type: "scatter3d", mode: "markers+text", name: "Flight object 2",
          x: [current.smc_pos_lon], y: [current.smc_pos_lat], z: [current.smc_pos_alt / 1000],
          marker: {color: "#f59e0b", size: 8, symbol: "diamond", line: {color: "#ffffff", width: 2}},
          text: ["✈"], textfont: {color: "#b45309", size: 16}, textposition: "top center",
          customdata: [[current["Seconds elapsed"], current.smc_pos_alt]],
          hovertemplate: "Seconds elapsed=%{customdata[0]:.3f}<br>Longitude=%{x:.5f}<br>Latitude=%{y:.5f}<br>M_POS_ALT=%{customdata[1]:,.0f} m<extra></extra>",
        },
      )
      if (player.state.showRoute1 && current.distance_m > player.state.maxDistance) {
        // A local metre projection keeps the warning sleeve cylindrical despite degree axes.
        const latRadians = current.M_POS_LAT * Math.PI / 180
        const p1 = [0, 0, current.M_POS_ALT]
        const p2 = [
          (current.smc_pos_lon - current.M_POS_LONG) * 111320 * Math.cos(latRadians),
          (current.smc_pos_lat - current.M_POS_LAT) * 111320,
          current.smc_pos_alt,
        ]
        const axis = p2.map((value, index) => value - p1[index])
        const axisLength = Math.hypot(...axis) || 1
        const unit = axis.map(value => value / axisLength)
        const reference = Math.abs(unit[2]) < 0.9 ? [0, 0, 1] : [0, 1, 0]
        const cross = (a, b) => [
          a[1] * b[2] - a[2] * b[1],
          a[2] * b[0] - a[0] * b[2],
          a[0] * b[1] - a[1] * b[0],
        ]
        const rawU = cross(unit, reference)
        const rawULength = Math.hypot(...rawU) || 1
        const basisU = rawU.map(value => value / rawULength)
        const basisV = cross(unit, basisU)
        const radiusMeters = 120
        const segmentCount = 20
        const angles = Array.from({length: segmentCount}, (_, index) => index * 2 * Math.PI / segmentCount)
        const rings = [p1, p2].map(center => angles.map(angle => {
          const point = center.map((value, index) => value + radiusMeters * (
            Math.cos(angle) * basisU[index] + Math.sin(angle) * basisV[index]
          ))
          return {
            M_POS_LONG: current.M_POS_LONG + point[0] / (111320 * Math.cos(latRadians)),
            M_POS_LAT: current.M_POS_LAT + point[1] / 111320,
            altitude: point[2] / 1000,
          }
        }))
        const vertices = rings.flat()
        const faceI = [], faceJ = [], faceK = []
        for (let index = 0; index < segmentCount; index += 1) {
          const next = (index + 1) % segmentCount
          // Two triangles per segment form a reliable open cylindrical sleeve.
          faceI.push(index, index)
          faceJ.push(next, segmentCount + next)
          faceK.push(segmentCount + next, segmentCount + index)
        }
        traces.push({
          type: "mesh3d", name: "Distance limit exceeded", showlegend: true,
          x: vertices.map(point => point.M_POS_LONG),
          y: vertices.map(point => point.M_POS_LAT),
          z: vertices.map(point => point.altitude),
          i: faceI, j: faceJ, k: faceK,
          color: "#f472b6", opacity: 0.42, flatshading: true, hoverinfo: "skip",
        })
      }
    }
    const layout = {
      height: 650, margin: {l: 96, r: 0, t: 20, b: 0},
      legend: {orientation: "h", y: 1.02, x: 0},
      // Reserve the plot's left margin for one vertical manipulation toolbar.
      modebar: {orientation: "v"},
      scene: {
        ...(events.length ? {annotations: visibleAnnotations()} : {}),
        xaxis: {title: {text: "Longitude (°)"}},
        yaxis: {title: {text: "Latitude (°)"}},
        zaxis: {title: {text: "Altitude (km)"}},
        aspectmode: "manual", aspectratio: {x: 1.25, y: 1.5, z: 0.9},
        camera: player.state.camera,
        dragmode: player.state.dragMode,
      },
    }
    player.rendering = true
    const config = {responsive: true, displaylogo: false}
    if (typeof plot.on === "function") {
      await window.Plotly.react(plot, traces, layout, config)
    } else {
      // The first render must initialize Plotly's event-emitting graph element.
      await window.Plotly.newPlot(plot, traces, layout, config)
    }
    const modebar = plot.querySelector(".modebar")
    if (modebar) {
      // Plotly injects toolbar styles after component CSS, so enforce the left strip here.
      Object.assign(modebar.style, {
        position: "absolute", display: "flex", flexFlow: "column nowrap",
        left: "calc(4px + 1.5rem)", right: "auto", top: "auto", bottom: "9.1rem",
        transform: "none", width: "auto",
      })
      modebar.querySelectorAll(".modebar-group").forEach(group => {
        Object.assign(group.style, {
          display: "flex", flexFlow: "column nowrap", float: "none", width: "auto",
        })
      })
      modebar.querySelectorAll('.modebar-btn[data-attr="dragmode"]').forEach(button => {
        if (button.dataset.trajectoryToggleReady) return
        button.dataset.trajectoryToggleReady = "true"
        // Remember the pre-click state because Plotly handles the click before this listener.
        button.addEventListener("pointerdown", () => {
          button.dataset.trajectoryWasActive = String(button.classList.contains("active"))
        }, {capture: true})
        button.addEventListener("click", () => {
          if (button.dataset.trajectoryWasActive !== "true") return
          player.state.dragMode = false
          window.Plotly.relayout(plot, {"scene.dragmode": false})
          modebar.querySelectorAll('.modebar-btn[data-attr="dragmode"]').forEach(modeButton => {
            modeButton.classList.remove("active")
            modeButton.setAttribute("aria-pressed", "false")
          })
          scheduleStateSave()
        })
      })
    }
    player.rendering = false
  }

  function stopTimer() {
    if (player.timer !== null) clearInterval(player.timer)
    player.timer = null
  }

  function startTimer() {
    stopTimer()
    if (player.state.status !== "playing") return
    player.timer = setInterval(async () => {
      if (player.state.index >= lastIndex) {
        player.state.status = "stopped"
        stopTimer()
        saveState()
      } else {
        player.state.index += 1
        parentElement.ownerDocument.dispatchEvent(new Event("dashboard-playback-frame"))
      }
      renderMetrics()
      await renderPlot()
    }, 1000 / player.state.fps)
  }

  playButton.onclick = async () => {
    if (player.state.index >= lastIndex) player.state.index = 0
    player.state.status = "playing"
    // The current frame is already drawn, so start immediately without waiting on Plotly.
    renderMetrics(); startTimer(); scheduleStateSave()
  }
  pauseButton.onclick = () => {
    player.state.status = "paused"
    stopTimer(); renderMetrics(); scheduleStateSave()
  }
  resetButton.onclick = async () => {
    resetButton.classList.remove("reset-feedback")
    void resetButton.offsetWidth
    resetButton.classList.add("reset-feedback")
    player.state = {index: 0, status: "stopped", fps: 5, maxDistance: 2000, showRoute1: true, showRoute2: true, showOcean: Boolean(data.ocean), dragMode: "orbit", camera: data.defaultCamera}
    stopTimer(); renderMetrics(); await renderPlot()
    clearTimeout(player.resetTimer)
    // Delay the rerun-producing state save until the temporary gray feedback is visible.
    player.resetTimer = setTimeout(() => {
      resetButton.classList.remove("reset-feedback")
      saveState()
    }, 200)
  }
  fps.onchange = () => {
    player.state.fps = Number(fps.value)
    // Restart locally so the selected rate takes effect without a Streamlit rerun.
    startTimer()
    saveState()
  }
  maxDistance.oninput = async () => {
    player.state.maxDistance = Number(maxDistance.value)
    renderMetrics()
    await renderPlot()
  }
  maxDistance.onchange = () => {
    // Persist once after dragging so the warning threshold survives page reruns.
    saveState()
  }
  route1Toggle.onchange = async () => {
    if (!route1Toggle.checked && !(hasSecondary && route2Toggle.checked) && !(data.ocean && oceanToggle.checked)) {
      route1Toggle.checked = true
      return
    }
    player.state.showRoute1 = route1Toggle.checked
    renderMetrics(); await renderPlot(); saveState()
  }
  route2Toggle.onchange = async () => {
    if (!route2Toggle.checked && !route1Toggle.checked && !(data.ocean && oceanToggle.checked)) {
      route2Toggle.checked = true
      return
    }
    player.state.showRoute2 = route2Toggle.checked
    renderMetrics(); await renderPlot(); saveState()
  }
  oceanToggle.onchange = async () => {
    if (!oceanToggle.checked && !route1Toggle.checked && !(hasSecondary && route2Toggle.checked)) {
      oceanToggle.checked = true
      return
    }
    player.state.showOcean = oceanToggle.checked
    renderMetrics(); await renderPlot(); saveState()
  }
  progress.onpointerdown = () => {
    // Freeze automatic advancement while the user scrubs to a precise frame.
    stopTimer()
  }
  progress.oninput = async () => {
    player.state.index = Number(progress.value)
    renderMetrics()
    await renderPlot()
  }
  progress.onchange = () => {
    // Save the chosen frame once per completed seek, then resume if Play is active.
    saveState()
    startTimer()
  }

  renderMetrics()
  await renderPlot()
  if (!player.listening) {
    player.listening = true
    plot.on("plotly_relayout", event => {
      if (player.rendering) return
      if (Object.prototype.hasOwnProperty.call(event || {}, "scene.dragmode")) {
        player.state.dragMode = event["scene.dragmode"]
      }
      if (!event?.["scene.camera"] && !Object.prototype.hasOwnProperty.call(event || {}, "scene.dragmode")) return
      if (event?.["scene.camera"]) player.state.camera = event["scene.camera"]
      clearTimeout(player.cameraTimer)
      // Persist the final camera from every Plotly rotation mode after dragging ends.
      player.cameraTimer = setTimeout(saveState, 100)
    })
  }
  const exportButton = parentElement.querySelector("#trajectory-export")
  if (exportButton && setTriggerValue) {
    exportButton.hidden = false
    exportButton.onclick = () => {
      // The snapshot already includes pending changes. Prevent their timers from
      // starting a second rerun while Streamlit prepares the download.
      clearTimeout(player.cameraTimer)
      clearTimeout(player.stateTimer)
      clearTimeout(player.resetTimer)
      resetButton.classList.remove("reset-feedback")
      const scene = plot._fullLayout.scene
      const camera = scene._scene?.getCamera() ?? player.state.camera
      const view = {...player.state, camera, dragMode: scene.dragmode}
      setTriggerValue("export_snapshot", {
        dataset: data.datasetIdentity,
        view: JSON.parse(JSON.stringify(view)),
      })
    }
  }
  startTimer()
}
"""

_PLAYER_HTML = """
<details id="trajectory-skipped" hidden>
  <summary>⚠ Some flight annotations were skipped</summary>
  <ul></ul>
</details>
<div class="trajectory-metrics">
  <div><span>Status</span><strong id="trajectory-status"></strong></div>
  <div><span>Seconds elapsed</span><strong id="trajectory-elapsed"></strong></div>
  <div><span>M_POS_ALT</span><strong id="trajectory-altitude"></strong></div>
  <div><span>Position</span><strong id="trajectory-position"></strong></div>
  <div><span>Frame</span><strong id="trajectory-frame"></strong></div>
</div>
<div class="trajectory-graph-stage">
  <div id="trajectory-plot"></div>
  <div class="trajectory-route-toggles" aria-label="Visible flight layers">
    <label><input id="trajectory-route-1" type="checkbox" checked /><span class="route-color route-one"></span>MMC flight trajectory</label>
    <label id="trajectory-route-2-label"><input id="trajectory-route-2" type="checkbox" checked /><span class="route-color route-two"></span>SMC flight trajectory</label>
    <label id="trajectory-ocean-label" hidden><input id="trajectory-ocean" type="checkbox" checked /><span class="route-color ocean-object"></span>Ocean</label>
    <dl class="trajectory-velocities">
      <!-- <dt>Projected velocity</dt><dd id="trajectory-projected"></dd> -->
      <dt>Velocity</dt><dd id="trajectory-actual"></dd>
      <dt>Acceleration</dt><dd id="trajectory-acceleration"></dd>
      <dd id="trajectory-acceleration-g"></dd>
    </dl>
  </div>
  <div class="trajectory-fps-control">
    <label for="trajectory-fps">Playback rate (frames per second)</label>
    <select id="trajectory-fps">
      <option value="1">1 fps</option><option value="2">2 fps</option><option value="3">3 fps</option>
      <option value="4">4 fps</option><option value="5" selected>5 fps</option><option value="6">6 fps</option>
      <option value="7">7 fps</option><option value="8">8 fps</option><option value="9">9 fps</option>
      <option value="10">10 fps</option>
    </select>
  </div>
  <div class="trajectory-controls">
    <button id="trajectory-play" type="button">▶ Play</button>
    <button id="trajectory-pause" type="button">⏸ Pause</button>
    <button id="trajectory-reset" type="button">↻ Reset</button>
  </div>
</div>
<div class="trajectory-slider-control">
  <label id="trajectory-progress-text" for="trajectory-progress"></label>
  <input id="trajectory-progress" type="range" min="0" max="0" step="1" value="0" />
</div>
<div id="trajectory-distance-control" class="trajectory-slider-control" hidden>
  <label for="trajectory-max-distance">Maximum allowed distance: <strong id="trajectory-max-distance-value">2,000 m</strong></label>
  <input id="trajectory-max-distance" type="range" min="100" max="5000" step="100" value="2000" />
  <strong id="trajectory-distance-warning" class="trajectory-distance-warning" hidden></strong>
</div>
"""

_PLAYER_CSS = """
#trajectory-skipped { color: var(--st-text-color); border-left: 4px solid #d97706; padding: .4rem .75rem; }
#trajectory-skipped summary { cursor: pointer; font-weight: 600; }
#trajectory-skipped ul { max-height: 6rem; overflow: auto; overflow-wrap: anywhere; margin: .35rem 0; }
.trajectory-graph-stage { position: relative; min-width: 0; }
.trajectory-controls { position: absolute; left: 4px; bottom: 8px; z-index: 100; display: flex; flex-direction: column; gap: .45rem; margin: 0; width: 5.4rem; }
.trajectory-fps-control { position: absolute; left: calc(4px + 1.5rem); bottom: 27.4rem; z-index: 101; display: grid; gap: .3rem; width: 9.5rem; padding: .5rem; border: 1px solid var(--st-border-color); border-radius: .5rem; background: var(--st-background-color, #fff); color: var(--st-text-color); font-size: .72rem; }
.trajectory-route-toggles { position: absolute; top: 3.4rem; right: .5rem; z-index: 101; display: grid; gap: .35rem; padding: .5rem .65rem; border: 1px solid var(--st-border-color); border-radius: .5rem; background: var(--st-background-color, #fff); color: var(--st-text-color); font-size: .74rem; }
.trajectory-route-toggles label { display: flex; align-items: center; gap: .35rem; cursor: pointer; }
.trajectory-route-toggles label[hidden] { display: none; }
.trajectory-velocities { display: grid; grid-template-columns: auto auto; gap: .35rem .6rem; margin: .15rem 0 0; padding-top: .5rem; border-top: 1px solid var(--st-border-color, #cbd5e1); }
.trajectory-velocities dd { grid-column: 2; margin: 0; text-align: right; font-weight: 600; font-variant-numeric: tabular-nums; min-width: 8ch; white-space: nowrap; }
.trajectory-route-toggles input { margin: 0; accent-color: var(--st-primary-color); }
.route-color { width: .65rem; height: .65rem; border-radius: 50%; }.route-one { background: #2563eb; }.route-two { background: #7c3aed; }.ocean-object { border-radius: .15rem; background: #87CEEB; }
.trajectory-fps-control select { width: 100%; padding: .3rem; border: 1px solid var(--st-border-color); border-radius: .35rem; background: var(--st-secondary-background-color); color: var(--st-text-color); cursor: pointer; }
.trajectory-controls button { width: 5.4rem; min-width: 5.4rem; max-width: 5.4rem; height: 2.4rem; min-height: 2.4rem; padding: .25rem .2rem; border: 1px solid var(--st-border-color); border-radius: .5rem; background: var(--st-secondary-background-color); color: var(--st-text-color); cursor: pointer; font: inherit; font-size: .78rem; line-height: 1.1; white-space: nowrap; transition: background-color .15s ease, border-color .15s ease, box-shadow .15s ease, color .15s ease; }
#trajectory-play.is-active { border-color: #15803d; background: #16a34a; color: white; box-shadow: 0 0 0 3px rgba(22, 163, 74, .24); }
#trajectory-pause.is-active { border-color: #b45309; background: #f59e0b; color: #111827; box-shadow: 0 0 0 3px rgba(245, 158, 11, .28); }
#trajectory-reset.reset-feedback { border-color: #6b7280; background: #6b7280; color: white; box-shadow: 0 0 0 3px rgba(107, 114, 128, .22); }
#trajectory-progress, #trajectory-max-distance { width: 100%; accent-color: var(--st-primary-color); }
.trajectory-metrics { display: grid; grid-template-columns: repeat(5, minmax(0, 1fr)); gap: 1rem; margin: 1rem 0 0; color: var(--st-text-color); }
.trajectory-metrics div { display: flex; flex-direction: column; gap: .25rem; min-width: 0; }
.trajectory-metrics span { font-size: .78rem; }
.trajectory-metrics strong { font-size: 1.12rem; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
#trajectory-progress-text { display: block; color: var(--st-text-color); }
#trajectory-plot { min-width: 0; width: 100%; height: 650px; }
.trajectory-slider-control { position: relative; z-index: 20; display: grid; gap: .35rem; margin-top: 1rem; padding: .2rem 0; background: var(--st-background-color, #fff); pointer-events: auto; }
.trajectory-slider-control input[type="range"] { position: relative; z-index: 21; cursor: pointer; pointer-events: auto; touch-action: none; }
.trajectory-distance-warning { width: fit-content; color: #9d174d; background: rgba(249, 168, 212, .35); border: 1px solid rgba(236, 72, 153, .55); border-radius: .4rem; padding: .3rem .55rem; }
/* Plotly anchors this container at the right edge unless both levels are moved. */
#trajectory-plot .modebar-container { left: 0 !important; right: auto !important; width: 100% !important; pointer-events: none; }
#trajectory-plot .modebar { position: absolute !important; display: flex !important; flex-flow: column nowrap !important; gap: .2rem; left: calc(4px + 1.5rem) !important; right: auto !important; top: auto !important; bottom: 9.1rem !important; width: auto !important; transform: none !important; pointer-events: auto; }
#trajectory-plot .modebar-group { display: flex !important; flex-flow: column nowrap !important; gap: .2rem; float: none !important; width: auto !important; padding: 0 !important; }
#trajectory-plot .modebar-btn { display: flex !important; align-items: center; justify-content: center; float: none !important; width: 2.4rem !important; height: 2.4rem !important; padding: .45rem !important; border: 1px solid var(--st-border-color) !important; border-radius: .45rem !important; background: var(--st-secondary-background-color) !important; opacity: .82 !important; box-sizing: border-box !important; }
#trajectory-plot .modebar-btn:hover { border-color: var(--st-primary-color) !important; opacity: 1 !important; }
/* Plotly marks persistent manipulation modes active; preserve that state over local button styling. */
#trajectory-plot .modebar-btn.active { border-color: var(--st-primary-color) !important; background: var(--st-primary-color) !important; color: white !important; opacity: 1 !important; box-shadow: 0 0 0 3px color-mix(in srgb, var(--st-primary-color) 28%, transparent) !important; }
#trajectory-plot .modebar-btn.active svg path { fill: currentColor !important; }
@media (max-width: 800px) {
  .trajectory-metrics { grid-template-columns: repeat(2, minmax(0, 1fr)); }
  .trajectory-controls, .trajectory-controls button { width: 4.9rem; min-width: 4.9rem; max-width: 4.9rem; }
  .trajectory-controls button { font-size: .72rem; }
  .trajectory-fps-control { left: calc(4px + 1.25rem); width: 8.5rem; }
  #trajectory-plot .modebar { left: calc(4px + 1.25rem) !important; }
}
"""

_EXPORT_BUTTON = '<button id="trajectory-export" type="button" hidden>Export page as HTML</button>'

_TRAJECTORY_COMPONENT = st.components.v2.component(
    "trajectory_flight_player",
    # Plotly's document stylesheet and pointer handling require light DOM.
    isolate_styles=False,
    html=_EXPORT_BUTTON + _PLAYER_HTML,
    css=_PLAYER_CSS,
    js=_PLOTLY_SOURCE + _PLAYER_JS + "\nexport default renderFlightPlayer",
)


def reset_trajectory_player(key: str = TRAJECTORY_COMPONENT_KEY) -> None:
    """Restore playback and camera defaults before mounting a replaced dataset."""

    st.session_state[key] = {
        "simulation": {
            "index": 0,
            "status": "stopped",
            "fps": DEFAULT_FPS,
            "maxDistance": DEFAULT_MAX_DISTANCE_METERS,
            "showRoute1": True,
            "showRoute2": True,
            "showOcean": True,
            "dragMode": "orbit",
            "camera": DEFAULT_CAMERA,
        }
    }


def flight_export_view(dataset_identity: str, key: str = TRAJECTORY_COMPONENT_KEY) -> dict | None:
    """Read the one-run trigger only when it belongs to the active route."""
    component_state = st.session_state.get(key, {})
    snapshot = component_state.get("export_snapshot")
    if isinstance(snapshot, dict) and snapshot.get("dataset") == dataset_identity:
        view = snapshot.get("view")
        if isinstance(view, dict) and view:
            return view
    return None


def render_trajectory_player(
    route: pd.DataFrame,
    *,
    events=(),
    skipped=(),
    ocean: dict | None = None,
    dataset_identity: str | None = None,
    export_view: dict | None = None,
    key: str = TRAJECTORY_COMPONENT_KEY,
) -> None:
    """Mount one persistent browser player for the validated trajectory."""

    component_state = st.session_state.get(key, {})
    simulation = (
        component_state.get("simulation") if hasattr(component_state, "get") else None
    )
    if not simulation:
        simulation = {
            "index": 0,
            "status": "stopped",
            "fps": DEFAULT_FPS,
            "maxDistance": DEFAULT_MAX_DISTANCE_METERS,
            "showRoute1": True,
            "showRoute2": True,
            "showOcean": True,
            "dragMode": "orbit",
            "camera": DEFAULT_CAMERA,
        }
    report = current_html_export()
    if report is not None and report.destination is not None and export_view is None:
        # Headless runs have no browser snapshot and start from the fresh player state.
        export_view = simulation
    # JSON normalization converts pandas and NumPy scalar values for the frontend.
    has_secondary = all(column in route.columns for column in SECONDARY_TRAJECTORY_COLUMNS)
    selected_columns = [*TRAJECTORY_COLUMNS, *MOTION_COLUMNS]
    if has_secondary:
        route = route.copy()
        route["distance_m"] = trajectory_separation_meters(route)
        selected_columns.extend(SECONDARY_TRAJECTORY_COLUMNS)
        selected_columns.append("distance_m")
    rows = json.loads(route[selected_columns].to_json(orient="records"))
    data = {
        "rows": rows,
        "events": events,
        "skipped": skipped,
        "hasSecondary": has_secondary,
        "ocean": ocean,
        "initialState": simulation if export_view is None else export_view,
        "defaultCamera": DEFAULT_CAMERA,
        "datasetIdentity": dataset_identity,
        "exporting": export_view is not None,
    }
    _TRAJECTORY_COMPONENT(
        key=key,
        data=data,
        width="stretch",
        # Responsive metrics use three rows on narrow screens, so reserve enough
        # component height to keep both sliders inside the interactive host boundary.
        height=1200,
        on_simulation_change=lambda: None,
        on_export_snapshot_change=lambda: None,
    )

    if report is not None and export_view is not None:
        # Reuse the bounded rows and ocean prepared for the live mount.
        export_data = {name: data[name] for name in (
            "rows", "hasSecondary", "ocean", "defaultCamera", "events", "skipped"
        )}
        export_data["initialState"] = {**export_view, "status": "paused"}
        report.component(
            "renderFlightPlayer", export_data, html=_PLAYER_HTML,
            css=_PLAYER_CSS + """
[data-renderer="renderFlightPlayer"] {
  --st-border-color: #cbd5e1;
  --st-background-color: #fff;
  --st-secondary-background-color: #f1f5f9;
  --st-text-color: #1e293b;
  --st-primary-color: #2563eb;
}
""", js=_PLAYER_JS, dependencies=("plotly",),
        )
