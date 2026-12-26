// The native uploader owns the file bytes. Keep only a local hint for the picker.
function observeDrops(doc, state) {
  const controller = new AbortController()
  const options = {capture: true, signal: controller.signal}
  const inUploader = event => event.target.closest?.('[data-testid="stFileUploader"]')
  doc.addEventListener("drop", event => {
    if (!inUploader(event)) return
    const item = event.dataTransfer.items[0]
    const file = event.dataTransfer.files[0]
    state.pending = null
    if (file && item?.getAsFileSystemHandle && event.dataTransfer.files.length === 1) {
      // The browser grants access to the dropped item only within the drop event.
      const handle = item.getAsFileSystemHandle().catch(() => null)
      state.pending = {name: file.name, size: file.size, handle}
    }
  }, options)
  doc.addEventListener("change", event => {
    if (inUploader(event) && event.target.type === "file") state.pending = null
  }, options)
  return controller
}

async function chooseFolder(state) {
  const options = {mode: "readwrite"}
  if (state.hint) options.startIn = state.hint
  return window.showDirectoryPicker(options)
}

async function newFolder(parent) {
  for (let n = 1; ; n++) {
    const name = n === 1 ? "streamlit_pages" : "streamlit_pages_" + n
    try {
      await parent.getDirectoryHandle(name)
    } catch (error) {
      if (error.name === "NotFoundError") return parent.getDirectoryHandle(name, {create: true})
      if (error.name !== "TypeMismatchError") throw error
    }
  }
}

async function saveChunk(transfer, chunk, status, request) {
  if (chunk.index !== transfer.index || chunk.offset !== transfer.offset || transfer.writing) return
  transfer.writing = true
  try {
    if (!transfer.folder) {
      // Two tabs can finish simultaneously in the same user-selected directory.
      const reserve = () => newFolder(transfer.parent)
      transfer.folder = navigator.locks
        ? await navigator.locks.request("streamlit-pages-folder", reserve)
        : await reserve()
    }
    if (!transfer.stream) {
      const file = await transfer.folder.getFileHandle(chunk.name, {create: true})
      transfer.stream = await file.createWritable()
    }
    status.textContent = `Saving ${chunk.index + 1} of ${chunk.count} · ${chunk.name}`
    const bytes = Uint8Array.fromBase64
      ? Uint8Array.fromBase64(chunk.content)
      : Uint8Array.from(atob(chunk.content), c => c.charCodeAt(0))
    await transfer.stream.write(bytes)
    transfer.offset += bytes.length
    if (transfer.offset === chunk.size) {
      await transfer.stream.close()
      transfer.stream = null
      transfer.index++
      transfer.offset = 0
    }
    if (transfer.index === chunk.count) {
      transfer.message = `Saved to ${transfer.parent.name}/${transfer.folder.name}/`
      status.textContent = transfer.message
      transfer.parent = transfer.folder = null
      transfer.complete = true
      request(null)
    } else {
      request({job: transfer.job, index: transfer.index, offset: transfer.offset})
    }
  } catch (error) {
    await transfer.stream?.abort().catch(() => {})
    transfer.message = "Could not finish saving the reports. Download the ZIP below."
    status.textContent = transfer.message
    transfer.complete = true
    request(null)
  } finally {
    transfer.writing = false
  }
}

export default function ({parentElement, data, setTriggerValue, setStateValue}) {
  const button = parentElement.querySelector("button")
  const status = parentElement.querySelector("[role=status]")
  const doc = parentElement.ownerDocument
  // Inserting the projection form moves and remounts this control after upload.
  // Keep handles in this tab, scoped to the Streamlit session across that move.
  const slot = Symbol.for("flight-story.html-export")
  if (doc[slot]?.session !== data.session) doc[slot] = {session: data.session}
  const state = doc[slot]
  const observer = observeDrops(doc, state)
  if (state.upload !== data.upload) {
    const drop = state.pending
    state.upload = data.upload
    state.pending = null
    state.hint = null
    if (drop && drop.name === data.name && drop.size === data.size) {
      drop.handle.then(handle => {
        if (state.upload === data.upload && handle?.kind === "file") state.hint = handle
      })
    }
  }
  if (state.version !== data.version || data.failed) {
    state.version = data.version
    state.transfer?.stream?.abort().catch(() => {})
    state.transfer = null
    status.textContent = ""
  }
  const picker = window.isSecureContext && typeof window.showDirectoryPicker === "function"
  // Safari can upload the file but cannot grant access to its containing folder.
  const macPicker = !picker && data.macPicker
  const transfer = state.transfer
  if (transfer?.complete) status.textContent = transfer.message
  button.hidden = !data.visible
  button.disabled = data.disabled || Boolean(transfer && !transfer.complete)
  if (!picker) {
    status.textContent = button.hidden || button.disabled ? "" : macPicker
      ? "Choose the CSV’s folder in the macOS dialog to save streamlit_pages there."
      : "Folder access is unavailable here. You can download the reports as a ZIP after export."
  }
  button.onclick = async () => {
    button.disabled = true
    status.textContent = macPicker ? "Waiting for the macOS folder chooser…" : ""
    let parent
    if (picker) {
      try {
        parent = await chooseFolder(state)
      } catch (error) {
        if (error.name === "AbortError") {
          button.disabled = false
          return
        }
        status.textContent = "Folder access unavailable. You can download a ZIP when the export finishes."
      }
    }
    if (state.version !== data.version || !button.isConnected) return
    state.transfer = parent ? {parent, index: 0, offset: 0} : null
    setTriggerValue("export", {
      version: data.version, folder: Boolean(parent), folderName: parent?.name, macPicker
    })
  }

  const request = cursor => setStateValue("cursor", cursor)
  if (data.job && transfer && !transfer.complete) {
    if (data.transferError) {
      transfer.stream?.abort().catch(() => {})
      transfer.message = "Could not read the reports. Try the ZIP download."
      status.textContent = transfer.message
      transfer.complete = true
      request(null)
    } else if (!transfer.job) {
      transfer.job = data.job
      request({job: data.job, index: 0, offset: 0})
    } else if (transfer.job === data.job && data.chunk) {
      saveChunk(transfer, data.chunk, status, request)
    }
  }
  return () => observer.abort()
}
