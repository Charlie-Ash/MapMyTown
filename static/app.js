/*
  Map data tool: page behaviour.
  Loaded by index.html. Talks to the FastAPI server (server.py) through
  four endpoints:
    GET  /api/layers         which layers exist (builds the checkboxes)
    POST /api/validate       live area, errors and too-big layers while typing
    POST /api/parse-corners  "Use these corners" button
    POST /api/render         "Create map" → PNG image
  All rules (box checks, layer size limits) live on the server
  (mapdata/bbox.py, mapdata/layers.py); this file only sends values and
  shows the answers.
*/

// Page elements this script reads or changes (ids come from index.html).
const form = document.getElementById("box-form");
const inputs = ["north", "south", "east", "west"].map((id) => document.getElementById(id));
const layersBox = document.getElementById("layers");
const minorOption = document.getElementById("minor-option");
const includeMinor = document.getElementById("include-minor");
const legendBox = document.getElementById("legend");
const cornersText = document.getElementById("corners");
const useCornersBtn = document.getElementById("use-corners");
const areaLine = document.getElementById("area");
const createBtn = document.getElementById("create");
const message = document.getElementById("message");
const result = document.getElementById("result");
const emptyNote = document.getElementById("empty-note");
const preview = document.getElementById("preview");
const download = document.getElementById("download");

// State kept between actions:
//   layerRows  - per layer key: {checkbox, row, note, label}, built by loadLayers()
//   imageUrl   - the current image's temporary browser URL, released when
//                a new image replaces it
const layerRows = {};
let imageUrl = null;

// Waiting limits for "Create map", in milliseconds (used by createMap):
// when to tell the user that the map server is slow, and when to give up.
const SLOW_NOTICE_MS = 15_000;
const GIVE_UP_MS = 180_000;

// Reads the four inputs into the object shape server.py expects (BoxIn).
// An empty input becomes NaN, which JSON sends as null, so the server
// answers 422 and the page asks the user to fill in every box.
function readBox() {
  const [north, south, east, west] = inputs.map((input) => Number(input.value || NaN));
  return { north, south, east, west };
}

// Sends `body` as JSON to a server endpoint and returns the fetch Response.
// Used by the POST calls below. Network failures (server stopped) throw,
// and the callers catch them. `signal` is optional: createMap() passes a
// time limit, after which the request throws a TimeoutError.
async function postJSON(url, body, signal) {
  return fetch(url, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
    signal,
  });
}

// Reads the {"errors": [...]} list that server.py's error() helper sends.
// A 422 from FastAPI has a different shape (missing or invalid fields),
// so it becomes one friendly message instead.
async function readErrors(response) {
  if (response.status === 422) return ["Please fill in all four coordinates with numbers."];
  try {
    const data = await response.json();
    return data.errors ?? [`Unexpected server error (${response.status}).`];
  } catch {
    return [`Unexpected server error (${response.status}).`];
  }
}

// Shows messages in the box under the form. kind is "error" or "warning"
// and picks the colours in style.css. Uses textContent (not innerHTML), so
// text from the server can never be run as HTML.
function showMessage(lines, kind = "error") {
  message.replaceChildren(
    ...lines.map((text) => {
      const p = document.createElement("p");
      p.textContent = text;
      return p;
    }),
  );
  message.className = `message ${kind}`;
  message.hidden = false;
}

// Hides the message box (before each new action).
function clearMessage() {
  message.hidden = true;
  message.replaceChildren();
}

// Builds the layer checkboxes from GET /api/layers when the page loads:
// one row per layer with a checkbox, a colour swatch (CSS variable --c)
// and the name, plus an empty note for "box too big" messages. Layers
// marked default are ticked. The footpath option is moved under Roads.
async function loadLayers() {
  try {
    const response = await fetch("/api/layers");
    const layers = await response.json();
    document.getElementById("layers-loading").remove();

    for (const layer of layers) {
      const row = document.createElement("div");
      row.className = "layer-row";

      const label = document.createElement("label");
      const checkbox = document.createElement("input");
      checkbox.type = "checkbox";
      checkbox.value = layer.key;
      checkbox.checked = layer.default;
      const swatch = document.createElement("span");
      swatch.className = "swatch";
      swatch.style.setProperty("--c", layer.swatch);
      label.append(checkbox, swatch, layer.label);

      const note = document.createElement("small");
      note.className = "layer-note";

      row.append(label, note);
      layersBox.append(row);
      layerRows[layer.key] = { checkbox, row, note, label: layer.label };
    }

    // Footpaths belong to Roads: show the option right under the Roads row,
    // and keep it enabled only while Roads can be drawn.
    layerRows.roads?.row.after(minorOption);
    layerRows.roads?.checkbox.addEventListener("change", syncMinorOption);
    syncMinorOption();
  } catch {
    showMessage(["Could not load the layer list. Is the server running?"]);
  }
}

// Enables the "Include footpaths" option only when Roads is ticked and
// not blocked. Called when Roads changes and after each validation.
function syncMinorOption() {
  const roads = layerRows.roads?.checkbox;
  includeMinor.disabled = !roads || !roads.checked || roads.disabled;
}

// Greys out the layers the box is too big for (the `blocked` dict from
// /api/validate: key → reason) and re-enables the rest. A user's tick is
// kept while a layer is blocked, so it comes back by itself when the box
// gets smaller.
function applyBlocked(blocked) {
  for (const [key, { checkbox, row, note }] of Object.entries(layerRows)) {
    const reason = blocked[key];
    checkbox.disabled = Boolean(reason);
    row.classList.toggle("blocked", Boolean(reason));
    note.textContent = reason ?? "";
  }
  syncMinorOption();
}

// The layers to request: ticked and not disabled, in page order.
function selectedLayers() {
  return Object.entries(layerRows)
    .filter(([, { checkbox }]) => checkbox.checked && !checkbox.disabled)
    .map(([key]) => key);
}

// Live check: asks /api/validate about the current box and shows
// "Selected area ≈ 2.13 km²" or the first problem in red, then greys out
// layers that are too big for the box. Called (with a short delay, see
// scheduleAreaUpdate) whenever an input changes.
// Replies can arrive in a different order than they were asked for, so each
// check gets a number, and a reply is ignored once a newer check has started.
let latestCheck = 0;
async function updateArea() {
  const check = ++latestCheck;
  try {
    const response = await postJSON("/api/validate", readBox());
    if (!response.ok) {
      const [problem] = await readErrors(response);
      if (check !== latestCheck) return;
      areaLine.textContent = problem;
      areaLine.classList.add("error");
      applyBlocked({});
      return;
    }
    const { area_km2, errors, blocked } = await response.json();
    if (check !== latestCheck) return;
    areaLine.textContent = errors.length ? errors[0] : `Selected area ≈ ${area_km2.toFixed(2)} km²`;
    areaLine.classList.toggle("error", errors.length > 0);
    applyBlocked(blocked);
  } catch {
    if (check !== latestCheck) return;
    areaLine.textContent = "Server not reachable.";
    areaLine.classList.add("error");
  }
}

// Debounce: waits until typing pauses for 300 ms before calling
// updateArea(), so the server isn't asked on every single keystroke.
let areaTimer = null;
function scheduleAreaUpdate() {
  clearTimeout(areaTimer);
  areaTimer = setTimeout(updateArea, 300);
}

// "Use these corners" button: sends the pasted text to /api/parse-corners
// and, if it was readable, copies the four values into the inputs.
async function useCorners() {
  clearMessage();
  try {
    const response = await postJSON("/api/parse-corners", { text: cornersText.value });
    if (!response.ok) {
      showMessage(await readErrors(response));
      return;
    }
    const box = await response.json();
    inputs.forEach((input) => { input.value = box[input.id].toFixed(5); });
    updateArea();
  } catch {
    showMessage(["Server not reachable. Is uvicorn running?"]);
  }
}

// Pulls the filename out of a header like:
//   Content-Disposition: attachment; filename="map_24.1305_120.6800.png"
// Falls back to "map.png" if the header is missing.
function filenameFrom(response) {
  const header = response.headers.get("Content-Disposition") || "";
  const match = header.match(/filename="([^"]+)"/);
  return match ? match[1] : "map.png";
}

// Shows "Nothing found in this area for: Railways, Water" above the
// preview, from the X-Empty-Layers header (layer keys → page labels).
// Hides the note when every layer had data.
function showEmptyNote(response) {
  const keys = (response.headers.get("X-Empty-Layers") || "").split(",").filter(Boolean);
  emptyNote.textContent = keys.length
    ? `Nothing found in this area for: ${keys.map((k) => layerRows[k]?.label ?? k).join(", ")}`
    : "";
  emptyNote.hidden = keys.length === 0;
}

// Puts the button in or out of its "working" state: disabled with a
// spinner (.loading in style.css) and a progress text.
function setBusy(busy, text = "Create map") {
  createBtn.disabled = busy;
  createBtn.classList.toggle("loading", busy);
  createBtn.textContent = text;
}

// "Create map" (form submit): asks /api/render for the PNG with the chosen
// layers and options, then shows it as the preview and sets up the
// download link.
async function createMap(event) {
  event.preventDefault(); // stop the browser's default full-page form submit
  clearMessage();
  const layers = selectedLayers();
  if (layers.length === 0) {
    showMessage(["Choose at least one layer (greyed-out layers are too big for this box)."]);
    return;
  }
  setBusy(true, `Downloading ${layers.length} layer${layers.length > 1 ? "s" : ""}…`);
  const slowNotice = setTimeout(
    () => setBusy(true, "Still downloading, the map server is slow…"), SLOW_NOTICE_MS,
  );

  // Server call. 404 (nothing found) is shown as a warning, other errors
  // as errors. `finally` always restores the button, even after a failure.
  try {
    const response = await postJSON("/api/render", {
      ...readBox(),
      layers,
      include_minor: includeMinor.checked && !includeMinor.disabled,
      legend: legendBox.checked,
    }, AbortSignal.timeout(GIVE_UP_MS));
    if (!response.ok) {
      showMessage(await readErrors(response), response.status === 404 ? "warning" : "error");
      return;
    }

    // Success: the body is the PNG. Turn it into a temporary browser URL
    // that both the <img> and the download link can use, and release the
    // previous image's URL so it doesn't stay in memory.
    const blob = await response.blob();
    if (imageUrl) URL.revokeObjectURL(imageUrl);
    imageUrl = URL.createObjectURL(blob);
    preview.src = imageUrl;
    download.href = imageUrl;
    download.download = filenameFrom(response);
    showEmptyNote(response);
    result.hidden = false;
  } catch (err) {
    // Layers that finished downloading stay cached on the server, so
    // trying again continues from there.
    showMessage([err.name === "TimeoutError"
      ? "This is taking too long, so the page stopped waiting. Try again in a few minutes."
      : "Server not reachable. Is uvicorn running?"]);
  } finally {
    clearTimeout(slowNotice);
    setBusy(false);
  }
}

// Setup: connect page events to the functions above, build the layer
// list, then check the default box once (which also applies size limits).
form.addEventListener("submit", createMap);
useCornersBtn.addEventListener("click", useCorners);
inputs.forEach((input) => input.addEventListener("input", scheduleAreaUpdate));
loadLayers().then(updateArea);
