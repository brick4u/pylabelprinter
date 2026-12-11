"use strict";

const $ = id => document.getElementById(id);
const labelDimensions = ["width", "height"];
const kinds = {text: "Text", line: "Line", qrcode: "QR code", code128: "Code 128", svg: "SVG"};
const field = (key, label, type = "size", fallback = "") => ({key, label, type, fallback});
const pos = [field("left", "Left"), field("right", "Right"), field("top", "Top"), field("bottom", "Bottom")];
const fields = {
  text: [field("text", "Text", "textarea"), ...pos, field("size", "Font size", "size", "3mm"),
    field("width", "Text box width"), field("font", "Font", "font"), field("align", "Alignment", "align"),
    field("rotate", "Rotation (degrees)", "integer", "0"), field("baseline", "Use baseline", "checkbox"),
    field("bold", "Bold (bundled font)", "checkbox")],
  line: [field("width", "Thickness", "size", "1px"), field("start.x", "Start X"), field("start.y", "Start Y"),
    field("end.x", "End X"), field("end.y", "End Y")],
  qrcode: [field("data", "Data", "text"), ...pos, field("width", "Width", "size", "10mm"), field("height", "Height")],
  code128: [field("data", "Data", "text"), ...pos, field("width", "Width incl. quiet zones"),
    field("height", "Height", "size", "10mm"), field("rotate", "Rotation", "rotation")],
  svg: [...pos, field("width", "Width", "size", "10mm"), field("height", "Height")]
};
const svgSample = '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 20 20"><circle cx="10" cy="10" r="8" fill="black"/></svg>';
const initial = {
  text: {text: "Label text", size: "3mm"}, line: {start: {x: 2, y: 2}, end: {x: 12, y: 2}},
  qrcode: {data: "{serial}", width: "10mm"}, code128: {data: "{serial}", width: "32mm", height: "7mm"},
  svg: {data: svgSample, width: "8mm"}
};
let config = {templates: [], fonts: [], dpi: 203}, token, state;
let selected = -1, timer, templateSeq = 0, previewSeq = 0, previewAbort, imageURL, drag;
let mode = "work", vector, vectorReady = false, listHover = -1, workHover = -1;
const svgNS = "http://www.w3.org/2000/svg";
let fontRevision = 0, fontsBusy = false, previewFont, fontPreviewAbort, fontPreviewURL;

function node(tag, label, className) {
  const element = document.createElement(tag);
  if (className) element.className = className;
  if (label !== undefined) element.textContent = label;
  return element;
}

function notice(message = "", error = false, target = "status") {
  $(target).textContent = message;
  $(target).classList.toggle("error", error);
}

async function api(url, data, signal) {
  const options = {signal};
  if (data !== undefined) {
    options.method = "POST";
    options.body = data instanceof Blob ? data : JSON.stringify(data);
    options.headers = {"Content-Type": data instanceof Blob ? "application/octet-stream" : "application/json", "X-Label-CSRF": token};
  }
  const response = await fetch(url, options);
  if (!response.ok) {
    const result = await response.json().catch(() => ({}));
    throw new Error(result.error || `Request failed (${response.status}).`);
  }
  return response;
}

async function refresh() {
  const revision = fontRevision;
  applyConfig(await (await api("/api/state")).json(), revision);
  token = config.csrf;
}

function applyConfig(next, revision) {
  const fonts = config.fonts;
  config = {...next, fonts};
  if (revision === fontRevision && (next.fonts.length !== fonts.length || next.fonts.some((id, i) => id !== fonts[i]))) {
    updateFonts(next.fonts);
  }
  drawCatalog();
  drawHeader();
}

function drawFonts() {
  const list = $("fonts");
  list.replaceChildren();
  if (!config.fonts.length) list.append(node("li", "No custom fonts installed", "hint"));
  for (const id of config.fonts) {
    const item = node("li"), actions = node("div", undefined, "row");
    const preview = node("button", "Preview"), remove = node("button", "Delete", "danger");
    preview.type = remove.type = "button";
    preview.setAttribute("aria-label", `Preview font ${id}`);
    preview.setAttribute("aria-controls", "font-preview");
    remove.setAttribute("aria-label", `Delete font ${id}`);
    remove.classList.add("delete-font");
    preview.addEventListener("click", () => showFontPreview(id));
    remove.addEventListener("click", async () => {
      if (fontsBusy || !confirm(`Delete custom font “${id}”? Templates that use it will still reference it.`)) return;
      try {
        setFontsBusy(true);
        const result = await (await api(`/api/fonts/${encodeURIComponent(id)}/delete`, {})).json();
        ++fontRevision;
        updateFonts(result.fonts);
        notice(`Deleted font ${id}.`);
      } catch (error) {notice(error.message, true);}
      finally {setFontsBusy(false);}
    });
    actions.append(preview, remove);
    item.append(node("strong", id), actions);
    list.append(item);
  }
  setFontsBusy(fontsBusy);
}

function setFontsBusy(busy) {
  fontsBusy = busy;
  for (const button of document.querySelectorAll(".delete-font, #font-form button[type=submit]")) button.disabled = busy;
}

function fontPreviewStatus(message, error = false) {
  notice(message, error, "font-preview-status");
  $("font-preview-status").hidden = !message;
}

async function showFontPreview(id) {
  fontPreviewAbort?.abort();
  if (fontPreviewURL) URL.revokeObjectURL(fontPreviewURL);
  fontPreviewURL = undefined;
  const image = $("font-preview");
  image.hidden = true;
  image.removeAttribute("src");
  previewFont = id;
  if (!id) return fontPreviewStatus("");
  const controller = fontPreviewAbort = new AbortController();
  fontPreviewStatus(`Loading preview for ${id}…`);
  try {
    const response = await api(`/api/fonts/${encodeURIComponent(id)}/preview`, {}, controller.signal);
    const png = await response.blob();
    if (controller.signal.aborted) return;
    fontPreviewURL = URL.createObjectURL(png);
    image.src = fontPreviewURL;
    image.alt = `Sample text rendered in ${id}`;
    image.hidden = false;
    fontPreviewStatus(`Preview: ${id}`);
  } catch (error) {
    if (!controller.signal.aborted) fontPreviewStatus(`Could not preview ${id}: ${error.message}`, true);
  }
}

function updateFonts(fonts) {
  config.fonts = fonts;
  drawFonts();
  if (previewFont) showFontPreview(fonts.includes(previewFont) ? previewFont : undefined);
  if (!state) return;
  endDrag();
  drawHeader();
  updateFontMarkers();
  drawProperties();
  invalidateGeometry();
  schedulePreview(0);
}

function drawCatalog() {
  $("active").textContent = config.activeKnown ? config.active || "None" : "Unavailable";
  $("active").title = config.activeError || "";
  $("dpi").textContent = `${config.dpi} dpi`;
  const list = $("templates");
  list.replaceChildren();
  if (!config.templates.length) list.append(node("li", "No saved templates", "hint"));
  for (const id of config.templates) {
    const li = node("li"), button = node("button", id);
    button.type = "button";
    if (id === state?.id) button.setAttribute("aria-current", "true");
    if (id === config.activeId) button.append(node("span", "Active", "badge"));
    button.addEventListener("click", () => openTemplate(id));
    li.append(button);
    list.append(li);
  }
}

function drawHeader() {
  if (!state) return;
  const active = state.id && state.id === config.activeId;
  $("document-name").textContent = state.id || "Untitled template";
  $("document-state").textContent = active ? (state.dirty ? "Active label protected · Save as a new template" : "Active label protected") :
    state.dirty || !state.id ? "Unsaved changes" : "Saved on this device";
  $("save").disabled = !!active || Boolean(state.id && (!state.dirty || !config.activeKnown));
  const missing = [...new Set(state.template.elements.map(missingFont).filter(Boolean))].sort();
  $("activate").disabled = !state.id || state.dirty || !!active || missing.length > 0;
  const warning = $("font-warning");
  const message = missing.length ? `Missing custom ${missing.length === 1 ? "font" : "fonts"}: ${missing.join(", ")}. Previews use the bundled font for affected text. All fonts must be installed before activation.` : "";
  warning.hidden = !missing.length;
  if (warning.textContent !== message) warning.textContent = message;
}

function missingFont(element) {
  return element.type === "text" && element.font && !config.fonts.includes(element.font) ? element.font : undefined;
}

function markElementFont(button, element, index) {
  const id = missingFont(element);
  const hit = button.classList.contains("element-hit");
  const label = `Element ${index + 1}: ${kinds[element.type]}${id ? ` — Missing font: ${id}` : ""}`;
  button.setAttribute("aria-label", label);
  button.classList.toggle("missing-font", Boolean(id));
  if (hit) {
    button.title = id ? `Missing font: ${id}` : "";
    button.querySelector(".element-number").textContent = `${index + 1}${id ? "!" : ""}`;
  } else {
    let badge = button.querySelector(".font-badge");
    if (!badge && id) {
      badge = node("span", "Missing font", "badge font-badge");
      badge.setAttribute("aria-hidden", "true");
      button.insertBefore(badge, button.querySelector(".element-number"));
    } else if (badge && !id) badge.remove();
  }
}

function updateFontMarkers() {
  [...$("elements").querySelectorAll(".element-row")].forEach((button, index) => {
    markElementFont(button, state.template.elements[index], index);
  });
  vector?.entries.forEach(({button}, index) => {
    if (button) markElementFont(button, state.template.elements[index], index);
  });
}

function template(value = {}) {
  return {label: {width: "40mm", height: "30mm", ...value.label}, elements: value.elements || []};
}

function load(value, id = null, version = null, raw = null, dirty = false) {
  endDrag();
  state = {template: template(value), id, version, raw, dirty, edit: 0};
  selected = -1;
  for (const key of labelDimensions) $(key).value = labelMillimeters(state.template.label[key]);
  drawCatalog();
  drawHeader();
  drawElements();
  drawProperties();
  clearVector();
  clearImage();
  sizePaper();
  schedulePreview(0);
}

function canDiscard() {
  return !state?.dirty || confirm("Discard unsaved template changes?");
}

async function openTemplate(id, check = true) {
  if (id === state.id) {
    ++templateSeq;
    notice();
    return;
  }
  if (drag || (check && !canDiscard())) return;
  const current = state, edit = state.edit, seq = ++templateSeq;
  const stillCurrent = () => seq === templateSeq && state === current && state.edit === edit && !drag;
  notice();
  try {
    const data = await (await api(`/api/templates/${id}`)).json();
    if (!stillCurrent()) return;
    load(data.template, id, data.version, data.yaml);
  } catch (error) {
    if (stillCurrent()) notice(`Could not open ${id}: ${error.message} Still editing ${current.id || "the current draft"}.`, true);
  }
}

function change(positionOnly = false) {
  endDrag();
  state.raw = null;
  state.dirty = true;
  state.edit += 1;
  drawHeader();
  if (!positionOnly) invalidateGeometry();
  if (mode === "print" || !vector) sizePaper();
  schedulePreview(positionOnly ? 120 : 350);
}

function elementButton(index, element, inList) {
  const button = node("button", inList ? kinds[element.type] : undefined, inList ? "element-row" : "element-hit");
  button.type = "button";
  button.dataset.index = index;
  const number = node("span", String(index + 1), "element-number");
  number.setAttribute("aria-hidden", "true");
  button.append(number);
  markElementFont(button, element, index);
  button.addEventListener("pointerenter", () => {
    if (inList) listHover = index;
    else workHover = index;
    highlightElements();
  });
  button.addEventListener("pointerleave", () => {
    if (inList && listHover === index) listHover = -1;
    if (!inList && workHover === index) workHover = -1;
    highlightElements();
  });
  button.addEventListener("click", () => select(index));
  button.addEventListener("keydown", event => nudge(event, index));
  return button;
}

function drawElements() {
  const list = $("elements");
  listHover = -1;
  list.replaceChildren();
  if (!state.template.elements.length) list.append(node("li", "No elements yet", "hint"));
  state.template.elements.forEach((element, index) => {
    const li = node("li"), button = elementButton(index, element, true);
    button.title = (element.text || element.src || (element.type !== "svg" && element.data) || "").slice(0, 100);
    li.append(button);
    list.append(li);
  });
  highlightElements();
}

function highlightElements() {
  const active = index => index === selected || (!drag && (index === listHover || index === workHover));
  for (const button of $("elements").querySelectorAll(".element-row")) {
    const index = Number(button.dataset.index);
    button.classList.toggle("highlighted", active(index));
    if (index === selected) button.setAttribute("aria-current", "true");
    else button.removeAttribute("aria-current");
  }
  vector?.entries.forEach(({button}, index) => {
    if (!button) return;
    button.classList.toggle("highlighted", vectorReady && active(index));
    button.classList.toggle("selected", index === selected);
    button.setAttribute("aria-pressed", String(index === selected));
  });
}

function select(index) {
  if (drag || selected === index) return;
  selected = index;
  highlightElements();
  drawProperties();
}

function property(element, spec) {
  const label = node("label", spec.label);
  const [main, sub] = spec.key.split(".");
  const target = sub ? element[main] : element;
  const key = sub || main;
  let input, missingOption;
  if (["font", "align", "rotation"].includes(spec.type)) {
    input = node("select");
    const options = spec.type === "font" ? [["", "Bundled DejaVu Sans"], ...config.fonts.map(id => [id, id])] :
      spec.type === "align" ? [["", "Left (default)"], ["center", "Center"], ["right", "Right"]] :
        [["", "0°"], ["90", "90°"], ["180", "180°"], ["270", "270°"]];
    const missing = spec.type === "font" && missingFont(element);
    if (missing) {
      missingOption = node("option", `${missing} (missing font)`);
      missingOption.value = missing;
      missingOption.disabled = true;
      input.append(missingOption);
      label.classList.add("missing-font-field");
      input.setAttribute("aria-invalid", "true");
    }
    options.forEach(([value, name]) => {
      const option = node("option", name);
      option.value = value;
      input.append(option);
    });
    input.value = (spec.type === "rotation" && target[key] === 0) || (spec.type === "align" && target[key] === "left") ? "" : target[key] ?? "";
  } else {
    input = node(spec.type === "textarea" ? "textarea" : "input");
    if (spec.type === "checkbox") {
      input.type = "checkbox";
      input.checked = target[key] === true;
      label.className = "checkbox";
    } else {
      input.value = target[key] ?? "";
      input.placeholder = spec.fallback;
      input.maxLength = ["text", "textarea"].includes(spec.type) ? spec.key === "src" ? 124 : element.type === "svg" ? 32768 : element.type === "code128" ? 128 : 320 : 24;
      if (spec.type === "textarea") {
        input.rows = element.type === "svg" ? 6 : 3;
        label.classList.add("wide");
      }
      if (spec.type === "integer") input.inputMode = "numeric";
      if (spec.type === "size") input.inputMode = "decimal";
    }
  }
  input.addEventListener("input", () => {
    if (spec.type === "checkbox") target[key] = input.checked;
    else if (!input.value && !sub && !["data", "text", "src"].includes(key)) delete target[key];
    else if (["integer", "rotation"].includes(spec.type) && /^-?\d+$/.test(input.value)) target[key] = Number(input.value);
    else target[key] = input.value;
    if (spec.type === "font") {
      if (missingOption && !missingFont(element)) {
        missingOption.remove();
        label.classList.remove("missing-font-field");
        input.removeAttribute("aria-invalid");
      }
      updateFontMarkers();
    }
    change();
  });
  label.append(input);
  return label;
}

function drawProperties() {
  const panel = $("properties");
  panel.replaceChildren();
  if (selected === -1) return;
  const element = state.template.elements[selected];
  panel.append(node("h3", `Edit ${kinds[element.type]}`));
  const grid = node("div", undefined, "fields");
  if (element.type === "svg") grid.append(property(element, field("data", "SVG markup", "textarea")));
  grid.append(...fields[element.type].map(spec => property(element, spec)));
  panel.append(grid);
  if (["qrcode", "code128", "text"].includes(element.type)) {
    panel.append(node("p", "Placeholders: {serial}, {serial_display}, {serial_display_wide}.", "hint"));
  }
  const remove = node("button", "Delete element", "danger");
  remove.type = "button";
  remove.addEventListener("click", () => {
    endDrag();
    state.template.elements.splice(selected, 1);
    selected = Math.min(selected, state.template.elements.length - 1);
    clearVector();
    drawElements();
    drawProperties();
    change();
  });
  panel.append(remove);
}

function mm(value, fallback = 0) {
  const parsed = /^([0-9]+(?:\.[0-9]*)?|\.[0-9]+)\s*(mm|px|pt)?$/.exec(String(value ?? "").trim());
  return parsed ? Number(parsed[1]) * ({mm: 1, px: 25.4 / 203, pt: 25.4 / 72}[parsed[2] || "mm"]) : fallback;
}

function labelMillimeters(value) {
  if (typeof value === "number") return value;
  const converted = mm(value, "");
  // Trim floating-point noise from legacy units for display only.
  return typeof converted === "number" && /(?:px|pt)\s*$/.test(value) ? Number(converted.toFixed(6)) : converted;
}

function labelSize() {
  return [Math.max(1, Math.min(150, mm(state.template.label.width, 40))),
    Math.max(1, Math.min(150, mm(state.template.label.height, 30)))];
}

function sizePaper() {
  const [w, h] = mode === "work" && vector ? [vector.width, vector.height] : labelSize();
  const paper = $("paper");
  paper.style.aspectRatio = `${w} / ${h}`;
  paper.style.width = `min(100%, ${Math.round(350 * Math.min(1.7, w / h))}px)`;
}

const svgTags = new Set("g svg defs path rect circle ellipse line polyline polygon title desc".split(" "));
const svgGeometry = new Set("x y x1 y1 x2 y2 cx cy r rx ry width height viewBox points transform d preserveAspectRatio shape-rendering overflow".split(" "));
const svgPaint = new Set("fill fill-rule fill-opacity stroke stroke-width stroke-linecap stroke-linejoin stroke-miterlimit stroke-opacity stroke-dasharray stroke-dashoffset opacity clip-rule display visibility color".split(" "));
const safePaint = /^(?:[\w# .,%+\-]+|rgba?\([0-9.%+\-, ]+\))$/;

function artworkGroup(markup) {
  // Parse inert XML and recreate only non-referencing SVG geometry in the live document.
  // Never import the parsed subtree: scripts, events, style, href, ids and foreign nodes stay out.
  if (typeof markup !== "string" || /<!\s*(?:DOCTYPE|ENTITY)|<\?/i.test(markup)) throw new Error("Invalid SVG artwork.");
  const root = new DOMParser().parseFromString(`<svg xmlns="${svgNS}">${markup}</svg>`, "image/svg+xml").documentElement;
  if (root.namespaceURI !== svgNS || root.localName !== "svg" || root.children.length !== 1 ||
      root.firstElementChild.localName !== "g") throw new Error("Invalid SVG artwork.");
  function copy(source) {
    if (source.namespaceURI !== svgNS || !svgTags.has(source.localName)) throw new Error("Unsupported SVG artwork.");
    const result = document.createElementNS(svgNS, source.localName);
    for (const {namespaceURI, name, value} of source.attributes) {
      if (namespaceURI) continue;
      if (svgGeometry.has(name) || (svgPaint.has(name) && safePaint.test(value))) result.setAttribute(name, value);
    }
    if (source.localName === "title" || source.localName === "desc") result.textContent = source.textContent;
    else for (const child of source.children) result.append(copy(child));
    return result;
  }
  const group = document.createElementNS(svgNS, "g");
  group.append(copy(root.firstElementChild));
  return group;
}

function positionEntry(entry, dx, dy) {
  const {group, button, bounds} = entry;
  if (dx || dy) group.setAttribute("transform", `translate(${dx} ${dy})`);
  else group.removeAttribute("transform");
  if (!button) return;
  const {width, height} = vector, [x, y, w, h] = bounds;
  const left = Math.max(0, x + dx), top = Math.max(0, y + dy);
  const right = Math.min(width, x + dx + w), bottom = Math.min(height, y + dy + h);
  // Only outline the portion on the paper. Keep the captured node rendered during a drag.
  button.hidden = drag?.entry !== entry && (right < left || bottom < top);
  button.style.left = `${100 * Math.min(width, left) / width}%`;
  button.style.top = `${100 * Math.min(height, top) / height}%`;
  button.style.width = `${100 * Math.max(0, right - left) / width}%`;
  button.style.height = `${100 * Math.max(0, bottom - top) / height}%`;
}

function drawVector(result) {
  const {width, height, elements} = result;
  if (!Number.isFinite(width) || !Number.isFinite(height) || width <= 0 || height <= 0 ||
      !Array.isArray(elements) || elements.length !== state.template.elements.length) throw new Error("Invalid SVG preview geometry.");
  const entries = elements.map(({svg, bounds}, index) => {
    const group = artworkGroup(svg);
    let button;
    if (bounds !== null) {
      if (!Array.isArray(bounds) || bounds.length !== 4 || !bounds.every(Number.isFinite) || bounds[2] < 0 || bounds[3] < 0) {
        throw new Error("Invalid SVG element bounds.");
      }
      button = elementButton(index, state.template.elements[index], false);
      button.addEventListener("pointerdown", event => startDrag(event, index));
    }
    return {group, button, bounds, dx: 0, dy: 0};
  });
  const focus = document.activeElement?.closest(".element-hit");
  const artwork = $("artwork");
  vector = {width, height, entries};
  vectorReady = true;
  artwork.setAttribute("viewBox", `0 0 ${width} ${height}`);
  artwork.replaceChildren(...entries.map(entry => entry.group));
  $("overlays").replaceChildren(...entries.map(entry => entry.button).filter(Boolean));
  $("work-surface").classList.remove("stale");
  workHover = -1;
  entries.forEach(entry => positionEntry(entry, 0, 0));
  sizePaper();
  if (focus) {
    const replacement = entries[Number(focus.dataset.index)]?.button;
    if (replacement && !replacement.hidden) replacement.focus({preventScroll: true});
    else $("elements").querySelectorAll(".element-row")[Number(focus.dataset.index)]?.focus({preventScroll: true});
  }
  highlightElements();
}

function invalidateGeometry() {
  workHover = -1;
  vectorReady = false;
  $("work-surface").classList.add("stale");
  highlightElements();
}

function clearVector() {
  vector = undefined;
  $("artwork").replaceChildren();
  $("overlays").replaceChildren();
  invalidateGeometry();
}

function translateElement(original, dx, dy) {
  const element = structuredClone(original);
  const size = vectorReady ? [vector.width, vector.height] : labelSize();
  const deltas = [dx, dy].map((delta, i) => {
    if (!delta) return 0;
    const axis = i ? "y" : "x";
    const primary = i ? "top" : "left", opposite = i ? "bottom" : "right";
    const reverse = !(primary in original) && opposite in original;
    const key = reverse ? opposite : primary;
    const coordinates = element.type === "line" ? [mm(original.start[axis]), mm(original.end[axis])] : [mm(original[key])];
    const amount = Math.round(delta * 1000) / 1000 * (reverse ? -1 : 1);
    // Existing artwork outside its allowed range can move inward without jumping on drag start.
    const step = Math.max(Math.min(0, -Math.min(...coordinates)), Math.min(Math.max(0, size[i] - Math.max(...coordinates)), amount));
    if (!step) return 0;
    const shift = value => Number((value + step).toFixed(12));
    if (element.type === "line") {
      element.start[axis] = shift(coordinates[0]);
      element.end[axis] = shift(coordinates[1]);
    } else element[key] = shift(coordinates[0]);
    return reverse ? -step : step;
  });
  return {element, dx: deltas[0], dy: deltas[1]};
}

function commitMove(index, {element, dx, dy}) {
  if (!dx && !dy) return false;
  const entry = vectorReady && vector?.entries[index];
  if (entry) {
    entry.dx += dx;
    entry.dy += dy;
    positionEntry(entry, entry.dx, entry.dy);
  }
  state.template.elements[index] = element;
  drawProperties();
  change(true);
  return true;
}

function startDrag(event, index) {
  if (drag || !vectorReady || event.button !== 0 || !event.isPrimary) return;
  const handle = event.currentTarget, pointer = event.pointerId, entry = vector.entries[index];
  const {width, height} = $("paper").getBoundingClientRect();
  if (!width || !height) return;
  ++templateSeq;
  const interrupted = $("paper").classList.contains("pending");
  cancelPreview();
  select(index);
  handle.focus({preventScroll: true});
  const original = state.template.elements[index];
  const scaleX = vector.width / width, scaleY = vector.height / height;
  const startX = event.clientX, startY = event.clientY;
  let moved = false, result;
  const motion = event => {
    if (event.pointerId !== pointer) return;
    const x = event.clientX - startX, y = event.clientY - startY;
    if (moved || Math.abs(x) + Math.abs(y) >= 3) {
      moved = true;
      result = translateElement(original, x * scaleX, y * scaleY);
      positionEntry(entry, entry.dx + result.dx, entry.dy + result.dy);
    }
  };
  const finish = event => {
    if (event.pointerId !== pointer) return;
    if (event.type === "pointerup") motion(event);
    endDrag(event.type === "pointerup" ? result : undefined, true);
  };
  drag = {
    index, interrupted, entry,
    release() {
      handle.removeEventListener("pointermove", motion);
      for (const type of ["pointerup", "pointercancel", "lostpointercapture"]) handle.removeEventListener(type, finish);
      if (handle.hasPointerCapture(pointer)) handle.releasePointerCapture(pointer);
    }
  };
  handle.setPointerCapture(pointer);
  handle.addEventListener("pointermove", motion);
  for (const type of ["pointerup", "pointercancel", "lostpointercapture"]) handle.addEventListener(type, finish);
  $("work-surface").classList.add("dragging");
  highlightElements();
}

function endDrag(result, resumePreview = false) {
  if (!drag) return;
  const {index, entry, interrupted, release} = drag;
  drag = undefined;
  release();
  $("work-surface").classList.remove("dragging");
  if (!result || !commitMove(index, result)) {
    positionEntry(entry, entry.dx, entry.dy);
    if (interrupted && resumePreview) schedulePreview(0);
  }
  highlightElements();
}

function nudge(event, index) {
  const direction = {ArrowLeft: [-1, 0], ArrowRight: [1, 0], ArrowUp: [0, -1], ArrowDown: [0, 1]}[event.key];
  if (!direction || drag || mode !== "work") return;
  event.preventDefault();
  select(index);
  const step = event.shiftKey ? 1 : 0.125;
  commitMove(index, translateElement(state.template.elements[index], direction[0] * step, direction[1] * step));
}

function clearImage() {
  if (imageURL) URL.revokeObjectURL(imageURL);
  imageURL = null;
  $("image").hidden = true;
  $("image").removeAttribute("src");
}

function cancelPreview() {
  ++previewSeq;
  previewAbort?.abort();
  clearTimeout(timer);
  $("paper").classList.remove("pending");
  notice("", false, "preview-status");
}

function setMode(next) {
  if (mode === next) return;
  endDrag();
  mode = next;
  $("mode-work").setAttribute("aria-pressed", String(mode === "work"));
  $("mode-print").setAttribute("aria-pressed", String(mode === "print"));
  $("work-surface").hidden = mode !== "work";
  $("work-hint").hidden = mode !== "work";
  $("print-hint").hidden = mode !== "print";
  workHover = -1;
  highlightElements();
  clearImage();
  sizePaper();
  schedulePreview(0);
}

function schedulePreview(delay = 350) {
  cancelPreview();
  if (!token || drag) return;
  const seq = previewSeq, work = mode === "work";
  $("paper").classList.add("pending");
  notice("Updating preview…", false, "preview-status");
  timer = setTimeout(async () => {
    previewAbort = new AbortController();
    try {
      const response = await api(work ? "/api/vector-preview" : "/api/preview",
        {template: state.template, serial: $("serial").value.trim()}, previewAbort.signal);
      const data = await (work ? response.json() : response.blob());
      if (seq !== previewSeq) return;
      if (work) drawVector(data);
      else {
        clearImage();
        imageURL = URL.createObjectURL(data);
        $("image").src = imageURL;
        $("image").hidden = false;
      }
      notice("", false, "preview-status");
    } catch (error) {
      if (seq === previewSeq) notice(`Preview: ${error.message}`, true, "preview-status");
    } finally {
      if (seq === previewSeq) $("paper").classList.remove("pending");
    }
  }, delay);
}

async function currentYaml() {
  if (state.raw !== null) return state.raw;
  return (await api("/api/yaml", {template: state.template})).text();
}

async function yamlDialog(importing) {
  const dialog = $("yaml-dialog");
  notice("", false, "yaml-status");
  $("yaml-file").value = "";
  $("yaml-text").value = "";
  $("yaml-title").textContent = importing ? "Import native YAML" : "Native YAML / export";
  dialog.showModal();
  if (!importing) {
    try {$("yaml-text").value = await currentYaml();}
    catch (error) {notice(error.message, true, "yaml-status");}
  }
}

async function save(id, existing) {
  const current = state, edit = state.edit;
  const data = {id, existing, version: state.version};
  if (state.raw !== null) data.yaml = state.raw;
  else data.template = state.template;
  const done = await (await api("/api/templates", data)).json();
  if (current === state) {
    state.id = done.id;
    state.version = done.version;
    state.dirty = state.edit !== edit;
    drawHeader();
  }
  await refresh();
  notice(`Saved ${done.id}. The active label was not changed.`);
}

function saveDialog() {
  $("save-id").value = state.id ? `${state.id.slice(0, 59)}-copy` : "";
  notice("", false, "save-status");
  $("save-dialog").showModal();
  $("save-id").select();
}

function connect() {
  $("new").addEventListener("click", () => {if (canDiscard()) {load({}, null, null, null, true); notice();}});
  $("import").addEventListener("click", () => yamlDialog(true));
  $("yaml").addEventListener("click", () => yamlDialog(false));
  $("yaml-file").addEventListener("change", async () => {
    const file = $("yaml-file").files[0];
    if (!file) return;
    if (file.size > 131072) return notice("YAML exceeds 128 KiB.", true, "yaml-status");
    try {$("yaml-text").value = new TextDecoder("utf-8", {fatal: true}).decode(await file.arrayBuffer());}
    catch {notice("YAML must use UTF-8.", true, "yaml-status");}
  });
  $("yaml-use").addEventListener("click", async () => {
    const yaml = $("yaml-text").value;
    if (yaml !== state.raw && !canDiscard()) return;
    try {
      const {template} = await (await api("/api/parse", {yaml})).json();
      const importing = $("yaml-title").textContent.startsWith("Import");
      load(template, importing ? null : state.id, importing ? null : state.version, yaml, true);
      $("yaml-dialog").close();
      notice("Loaded YAML into the editor. Save to store it on the device.");
    } catch (error) {notice(error.message, true, "yaml-status");}
  });
  $("yaml-copy").addEventListener("click", async () => {
    try {
      await navigator.clipboard.writeText($("yaml-text").value);
      notice("YAML copied.", false, "yaml-status");
    } catch {
      $("yaml-text").focus();
      $("yaml-text").select();
      notice("YAML selected. Use your browser’s copy command.", false, "yaml-status");
    }
  });
  $("yaml-download").addEventListener("click", async () => {
    try {
      const yaml = $("yaml-text").value;
      await api("/api/parse", {yaml});
      const url = URL.createObjectURL(new Blob([yaml], {type: "application/yaml"}));
      const link = node("a");
      link.href = url;
      link.download = `${state.id || "template"}.yaml`;
      link.click();
      setTimeout(() => URL.revokeObjectURL(url), 1000);
    } catch (error) {notice(error.message, true, "yaml-status");}
  });
  $("add").addEventListener("click", () => {
    if (state.template.elements.length >= 64) return notice("A template may have up to 64 elements.", true);
    endDrag();
    const type = $("new-kind").value, element = {type, ...structuredClone(initial[type])};
    if (type !== "line") {
      element.left = 2;
      const [, h] = labelSize();
      element.top = Math.min(2 + state.template.elements.length * 2, Math.max(0, h - 9));
    }
    state.template.elements.push(element);
    clearVector();
    drawElements();
    select(state.template.elements.length - 1);
    change();
  });
  for (const key of labelDimensions) {
    const input = $(key);
    input.addEventListener("input", () => {
      const value = input.valueAsNumber;
      if (!Number.isFinite(value) || value === labelMillimeters(state.template.label[key])) return;
      state.template.label[key] = value;
      change();
    });
    input.addEventListener("blur", () => {
      if (!Number.isFinite(input.valueAsNumber)) input.value = labelMillimeters(state.template.label[key]);
    });
  }
  $("serial").addEventListener("input", () => {
    endDrag();
    invalidateGeometry();
    schedulePreview();
  });
  $("mode-work").addEventListener("click", () => setMode("work"));
  $("mode-print").addEventListener("click", () => setMode("print"));
  $("overlays").addEventListener("click", event => {
    if (event.target === event.currentTarget) select(-1);
  });
  document.addEventListener("keydown", event => {
    if (event.key === "Escape" && drag) {
      event.preventDefault();
      endDrag(undefined, true);
    }
  });
  window.addEventListener("blur", () => endDrag(undefined, true));
  $("save").addEventListener("click", async () => {
    if (!state.id) return saveDialog();
    try {$("save").disabled = true; await save(state.id, true);}
    catch (error) {notice(error.message, true);}
    finally {drawHeader();}
  });
  $("save-copy").addEventListener("click", saveDialog);
  $("save-close").addEventListener("click", () => $("save-dialog").close());
  $("save-form").addEventListener("submit", async event => {
    event.preventDefault();
    const button = event.submitter;
    try {
      if (button) button.disabled = true;
      await save($("save-id").value.trim(), false);
      $("save-dialog").close();
    } catch (error) {notice(error.message, true, "save-status");}
    finally {if (button) button.disabled = false;}
  });
  $("activate").addEventListener("click", async () => {
    const {id} = state;
    if (!id || state.dirty || state.template.elements.some(missingFont) || !confirm(`Make ${id} the label used by the device?`)) return;
    try {
      $("activate").disabled = true;
      const revision = fontRevision;
      const next = await (await api("/api/activate", {id, version: state.version})).json();
      applyConfig({...config, ...next}, revision);
      if (config.activeId === id) notice(`Active label: ${id}.`);
      else notice(config.activeError || "The device did not confirm the requested label as active.", true);
    } catch (error) {notice(error.message, true);}
    finally {drawHeader();}
  });
  $("font-form").addEventListener("submit", async event => {
    event.preventDefault();
    if (fontsBusy) return;
    const id = $("font-id").value.trim(), file = $("font-file").files[0];
    if (!/^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$/.test(id) || !file || file.size > 2097152) {
      return notice("Enter a symbolic font ID and choose a TTF or OTF file up to 2 MiB.", true);
    }
    try {
      setFontsBusy(true);
      const result = await (await api(`/api/fonts/${id}`, file)).json();
      ++fontRevision;
      updateFonts(result.fonts);
      event.target.reset();
      notice(`Uploaded font ${id}. Select it in a text element’s Font setting.`);
    } catch (error) {notice(error.message, true);}
    finally {setFontsBusy(false);}
  });
  window.addEventListener("beforeunload", event => {
    if (state?.dirty) {event.preventDefault(); event.returnValue = "";}
  });
}

(async () => {
  load({});
  try {
    await refresh();
    $("serial").value = config.sample;
    connect();
    if (config.activeId) await openTemplate(config.activeId, false);
    else if (config.templates.length) await openTemplate(config.templates[0], false);
    if (!config.activeKnown) notice(config.activeError, true);
    schedulePreview(0);
  } catch (error) {notice(`Could not load the label editor: ${error.message}`, true);}
})();
