(() => {
  "use strict";

  const HANDLE_RADIUS = 6;
  const HANDLE_HIT_DIST = 10;

  const CURSORS = {
    nw: "nwse-resize",
    se: "nwse-resize",
    ne: "nesw-resize",
    sw: "nesw-resize",
    n: "ns-resize",
    s: "ns-resize",
    e: "ew-resize",
    w: "ew-resize",
    move: "move",
    pan: "grab",
    create: "crosshair",
  };

  // Application state
  const app = {
    workDir: "",
    outputDir: "",
    syncOutputDir: true,
    mode: "physical",
    dngSave: {
      lossless_compression: true,
      embed_fast_load_data: true,
      jpeg_preview: "full",
      hdr_enabled: true,
      hdr_mode: "full",
      exposure: 0,
    },
    files: [],
    fileByName: new Map(),      // filename -> fileEntry (O(1) lookup)
    filteredFiles: [],
    fileIndexByName: new Map(), // filename -> index in filteredFiles
    fileRowByName: new Map(),   // filename -> <li> DOM node (O(1) updates)
    currentIndex: -1,
    currentFilename: null,
    currentInfo: null,
    previewImg: null,
    exposedSource: null,       // offscreen canvas with exposure LUT applied (or previewImg if EV==0)
    exposedForImg: null,
    exposedForEv: 0,
    exposureRafId: null,
    fullWidth: 0,
    fullHeight: 0,
    zoom: 1,
    panX: 0,
    panY: 0,
    autoFit: true,
    // Auto-zoom to newly created crop & restore on undo/clear if user hasn't panned/zoomed
    preCreateView: null,
    preCreateCropSnapshot: null,
    viewDirtySinceAutoZoom: false,
    cropRect: null, // {x, y, width, height} in full display pixels
    aspectPreset: "free",
    aspectSwapped: false,
    undoStack: [],
    lastCommittedCrop: null,
    rememberedCrops: new Map(), // key: `${workDir}|${filename}` -> CropRect | null
    navToken: 0,
    isRemote: false,
    previewMaxDim: 2048,
    infoCache: new Map(),       // key -> infoPayload
    thumbImgCache: new Map(),   // key -> HTMLImageElement (max 48)
    fullImgCache: new Map(),    // key -> HTMLImageElement (max 16)
    inflightLoads: new Map(),   // cacheKey -> Promise
    preloadSession: 0,
    preloadPending: [],
    preloadActive: 0,
    preloadDelayTimer: null,
    activeInfoAbort: null,
    queuePending: 0,
    inFlightEnqueues: 0,
    seenFinishedJobIds: new Set(),
    queuePollTimer: null,
    // Interaction
    dragMode: null,
    dragStartCanvas: { x: 0, y: 0 },
    dragStartImg: { x: 0, y: 0 },
    dragOrigRect: null,
    dragOrigPan: { x: 0, y: 0 },
    spaceHeld: false,
    // Directory browser modal
    dirModalTarget: null, // "work" | "output"
    dirModalCurrentPath: "",
  };

  // DOM references
  const els = {
    inputWorkDir: document.getElementById("input-work-dir"),
    inputOutputDir: document.getElementById("input-output-dir"),
    btnApplyWork: document.getElementById("btn-apply-work"),
    btnApplyOutput: document.getElementById("btn-apply-output"),
    btnBrowseWork: document.getElementById("btn-browse-work"),
    btnBrowseOutput: document.getElementById("btn-browse-output"),
    optSyncOutput: document.getElementById("opt-sync-output"),
    modeSwitch: document.getElementById("mode-switch"),
    selectAspect: document.getElementById("select-aspect"),
    btnSwapAspect: document.getElementById("btn-swap-aspect"),
    btnZoomOut: document.getElementById("btn-zoom-out"),
    btnZoomIn: document.getElementById("btn-zoom-in"),
    btnZoomFit: document.getElementById("btn-zoom-fit"),
    btnZoom100: document.getElementById("btn-zoom-100"),
    zoomReadout: document.getElementById("zoom-readout"),
    btnRefresh: document.getElementById("btn-refresh"),
    btnHelp: document.getElementById("btn-help"),
    optLosslessComp: document.getElementById("opt-lossless-comp"),
    optFastLoad: document.getElementById("opt-fast-load"),
    optJpegPreview: document.getElementById("opt-jpeg-preview"),
    optHdrMode: document.getElementById("opt-hdr-mode"),
    optExposure: document.getElementById("opt-exposure"),
    exposureReadout: document.getElementById("exposure-readout"),
    btnResetExposure: document.getElementById("btn-reset-exposure"),
    btnSaveYaml: document.getElementById("btn-save-yaml"),
    fileCountLabel: document.getElementById("file-count-label"),
    fileFilter: document.getElementById("file-filter"),
    fileList: document.getElementById("file-list"),
    metaDims: document.getElementById("meta-dims"),
    metaFmt: document.getElementById("meta-fmt"),
    metaComp: document.getElementById("meta-comp"),
    hdrBadges: document.getElementById("hdr-badges"),
    nextOutputPreview: document.getElementById("next-output-preview"),
    canvasWrap: document.getElementById("canvas-wrap"),
    canvas: document.getElementById("crop-canvas"),
    overlayMsg: document.getElementById("canvas-overlay-msg"),
    coordX: document.getElementById("coord-x"),
    coordY: document.getElementById("coord-y"),
    coordW: document.getElementById("coord-w"),
    coordH: document.getElementById("coord-h"),
    btnPrev: document.getElementById("btn-prev"),
    btnNext: document.getElementById("btn-next"),
    btnFull: document.getElementById("btn-full"),
    btnClear: document.getElementById("btn-clear"),
    btnSave: document.getElementById("btn-save"),
    btnSaveNext: document.getElementById("btn-save-next"),
    statusText: document.getElementById("status-text"),
    queueBadge: document.getElementById("queue-badge"),
    codecStatus: document.getElementById("codec-status"),
    // Modals
    dirModal: document.getElementById("dir-modal"),
    dirModalTitle: document.getElementById("dir-modal-title"),
    dirModalClose: document.getElementById("dir-modal-close"),
    dirModalCancel: document.getElementById("dir-modal-cancel"),
    dirModalSelect: document.getElementById("dir-modal-select"),
    dirDrives: document.getElementById("dir-drives"),
    dirUpBtn: document.getElementById("dir-up-btn"),
    dirModalPath: document.getElementById("dir-modal-path"),
    dirGoBtn: document.getElementById("dir-go-btn"),
    dirModalDngCount: document.getElementById("dir-modal-dng-count"),
    dirModalList: document.getElementById("dir-modal-list"),
    helpModal: document.getElementById("help-modal"),
    helpModalClose: document.getElementById("help-modal-close"),
    toastContainer: document.getElementById("toast-container"),
  };

  const ctx = els.canvas.getContext("2d");

  function formatSize(bytes) {
    if (bytes < 1024) return `${bytes} B`;
    if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
    return `${(bytes / (1024 * 1024)).toFixed(2)} MB`;
  }

  function showToast(message, kind = "info", durationMs = 3600) {
    const div = document.createElement("div");
    div.className = `toast ${kind}`;
    div.textContent = message;
    els.toastContainer.appendChild(div);
    setTimeout(() => {
      div.remove();
    }, durationMs);
  }

  function setStatus(msg) {
    els.statusText.textContent = msg;
  }

  function setOverlayMsg(msg) {
    if (!msg) {
      els.overlayMsg.classList.add("hidden");
      els.overlayMsg.textContent = "";
    } else {
      els.overlayMsg.textContent = msg;
      els.overlayMsg.classList.remove("hidden");
    }
  }

  function getActiveAspectRatio(shiftHeld = false) {
    let ratio = null;
    switch (app.aspectPreset) {
      case "1:1": ratio = 1; break;
      case "3:2": ratio = 3 / 2; break;
      case "4:3": ratio = 4 / 3; break;
      case "16:9": ratio = 16 / 9; break;
      case "original":
        if (app.fullWidth > 0 && app.fullHeight > 0) {
          ratio = app.fullWidth / app.fullHeight;
        }
        break;
      default:
        ratio = shiftHeld ? 1 : null;
        break;
    }
    if (ratio !== null && app.aspectSwapped && ratio > 0) {
      ratio = 1 / ratio;
    }
    return ratio;
  }

  function clampRect(rect) {
    if (!rect || app.fullWidth <= 0 || app.fullHeight <= 0) return null;
    const x0 = Math.max(0, Math.min(Math.round(rect.x), app.fullWidth - 1));
    const y0 = Math.max(0, Math.min(Math.round(rect.y), app.fullHeight - 1));
    const x1 = Math.max(x0 + 1, Math.min(Math.round(rect.x + rect.width), app.fullWidth));
    const y1 = Math.max(y0 + 1, Math.min(Math.round(rect.y + rect.height), app.fullHeight));
    return { x: x0, y: y0, width: x1 - x0, height: y1 - y0 };
  }

  function rectsEqual(a, b) {
    if (a === b) return true;
    if (!a || !b) return false;
    return a.x === b.x && a.y === b.y && a.width === b.width && a.height === b.height;
  }

  function cropMemoryKey(filename) {
    return `${app.workDir}|${filename}`;
  }

  function rememberCurrentCrop(rect) {
    if (!app.currentFilename) return;
    const key = cropMemoryKey(app.currentFilename);
    const hadBefore = app.rememberedCrops.get(key) != null;
    app.rememberedCrops.set(key, rect ? { ...rect } : null);
    const hasNow = rect != null;
    if (hadBefore !== hasNow) {
      updateFileListRow(app.currentFilename);
    }
  }

  function setCropRect(rect, commit = true) {
    app.cropRect = clampRect(rect);
    syncCoordInputs();
    if (commit) {
      rememberCurrentCrop(app.cropRect);
      if (!rectsEqual(app.cropRect, app.lastCommittedCrop)) {
        app.undoStack.push(app.lastCommittedCrop ? { ...app.lastCommittedCrop } : null);
        if (app.undoStack.length > 50) app.undoStack.shift();
        app.lastCommittedCrop = app.cropRect ? { ...app.cropRect } : null;
      }
    }
    redraw();
  }

  function syncCoordInputs() {
    if (!app.cropRect) {
      els.coordX.value = 0;
      els.coordY.value = 0;
      els.coordW.value = 0;
      els.coordH.value = 0;
    } else {
      els.coordX.value = app.cropRect.x;
      els.coordY.value = app.cropRect.y;
      els.coordW.value = app.cropRect.width;
      els.coordH.value = app.cropRect.height;
    }
  }

  function formatEv(ev) {
    const val = Math.max(-5, Math.min(5, Math.round(Number(ev || 0) * 20) / 20));
    const sign = val >= 0 ? "+" : "";
    return `${sign}${val.toFixed(2)} EV`;
  }

  function buildExposureLut(ev) {
    const lut = new Uint8ClampedArray(256);
    const gain = Math.pow(2, Math.max(-5, Math.min(5, ev)));
    for (let i = 0; i < 256; i++) {
      const s = i / 255;
      const lin = s <= 0.04045 ? s / 12.92 : Math.pow((s + 0.055) / 1.055, 2.4);
      const adj = Math.max(0, Math.min(1, lin * gain));
      const out = adj <= 0.0031308 ? 12.92 * adj : 1.055 * Math.pow(adj, 1 / 2.4) - 0.055;
      lut[i] = Math.max(0, Math.min(255, Math.round(out * 255)));
    }
    return lut;
  }

  function getDrawablePreview() {
    if (!app.previewImg) return null;
    const ev = Number(app.dngSave.exposure || 0);
    if (Math.abs(ev) < 1e-4) {
      app.exposedSource = app.previewImg;
      app.exposedForImg = app.previewImg;
      app.exposedForEv = 0;
      return app.previewImg;
    }
    if (
      app.exposedSource &&
      app.exposedForImg === app.previewImg &&
      Math.abs(app.exposedForEv - ev) < 1e-4
    ) {
      return app.exposedSource;
    }

    const w = app.previewImg.naturalWidth || app.previewImg.width;
    const h = app.previewImg.naturalHeight || app.previewImg.height;
    if (w <= 0 || h <= 0) return app.previewImg;

    const off = document.createElement("canvas");
    off.width = w;
    off.height = h;
    const octx = off.getContext("2d", { willReadFrequently: true });
    octx.drawImage(app.previewImg, 0, 0, w, h);
    const imgData = octx.getImageData(0, 0, w, h);
    const data = imgData.data;
    const lut = buildExposureLut(ev);
    for (let i = 0; i < data.length; i += 4) {
      data[i] = lut[data[i]];
      data[i + 1] = lut[data[i + 1]];
      data[i + 2] = lut[data[i + 2]];
    }
    octx.putImageData(imgData, 0, 0);
    app.exposedSource = off;
    app.exposedForImg = app.previewImg;
    app.exposedForEv = ev;
    return off;
  }

  function markManualViewChange() {
    app.viewDirtySinceAutoZoom = true;
    app.preCreateView = null;
  }

  function zoomToCrop(rect, marginRatio = 0.12) {
    if (!app.previewImg || !rect || app.fullWidth <= 0) return;
    const { w, h } = getCanvasCssSize();
    if (w <= 10 || h <= 10) return;
    const marginX = Math.max(40, w * marginRatio);
    const marginY = Math.max(40, h * marginRatio);
    const availW = Math.max(20, w - 2 * marginX);
    const availH = Math.max(20, h - 2 * marginY);
    const targetZoom = Math.max(
      0.02,
      Math.min(16, Math.min(availW / Math.max(1, rect.width), availH / Math.max(1, rect.height)))
    );
    app.zoom = targetZoom;
    app.panX = (w - rect.width * targetZoom) / 2 - rect.x * targetZoom;
    app.panY = (h - rect.height * targetZoom) / 2 - rect.y * targetZoom;
    app.autoFit = false;
    els.zoomReadout.textContent = `${Math.round(app.zoom * 100)}%`;
    redraw();
  }

  function restorePreCreateViewIfClean() {
    if (!app.preCreateView || app.viewDirtySinceAutoZoom) return false;
    const saved = app.preCreateView;
    app.preCreateView = null;
    app.preCreateCropSnapshot = null;
    app.viewDirtySinceAutoZoom = false;
    if (saved.autoFit) {
      fitToWindow(false);
    } else {
      app.zoom = saved.zoom;
      app.panX = saved.panX;
      app.panY = saved.panY;
      app.autoFit = false;
      els.zoomReadout.textContent = `${Math.round(app.zoom * 100)}%`;
      redraw();
    }
    return true;
  }

  function clearCropWithViewRestore() {
    const hadCrop = app.cropRect !== null;
    setCropRect(null, true);
    if (hadCrop) {
      restorePreCreateViewIfClean();
    }
  }

  function undoCrop() {
    if (app.undoStack.length === 0) return;
    const prev = app.undoStack.pop();
    app.lastCommittedCrop = prev ? { ...prev } : null;
    app.cropRect = prev ? { ...prev } : null;
    rememberCurrentCrop(app.cropRect);
    syncCoordInputs();
    if (prev === null || rectsEqual(prev, app.preCreateCropSnapshot)) {
      restorePreCreateViewIfClean();
    }
    redraw();
    setStatus("Undid last crop adjustment");
  }

  function nudgeCrop(dx, dy, resize = false) {
    if (!app.cropRect || app.fullWidth <= 0) return;
    const r = app.cropRect;
    if (resize) {
      const nw = Math.max(2, Math.min(app.fullWidth - r.x, r.width + dx));
      const nh = Math.max(2, Math.min(app.fullHeight - r.y, r.height + dy));
      setCropRect({ x: r.x, y: r.y, width: nw, height: nh }, true);
    } else {
      const nx = Math.max(0, Math.min(app.fullWidth - r.width, r.x + dx));
      const ny = Math.max(0, Math.min(app.fullHeight - r.height, r.y + dy));
      setCropRect({ x: nx, y: ny, width: r.width, height: r.height }, true);
    }
  }

  // Canvas coordinate conversions
  function resizeCanvas() {
    const dpr = window.devicePixelRatio || 1;
    const rect = els.canvasWrap.getBoundingClientRect();
    els.canvas.width = Math.max(1, Math.round(rect.width * dpr));
    els.canvas.height = Math.max(1, Math.round(rect.height * dpr));
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    if (app.autoFit && app.previewImg) {
      fitToWindow(false);
    } else {
      redraw();
    }
  }

  function getCanvasCssSize() {
    const rect = els.canvasWrap.getBoundingClientRect();
    return { w: Math.max(1, rect.width), h: Math.max(1, rect.height) };
  }

  function imgToCanvas(ix, iy) {
    return { x: app.panX + ix * app.zoom, y: app.panY + iy * app.zoom };
  }

  function canvasToImg(cx, cy) {
    if (app.zoom <= 0) return { x: 0, y: 0 };
    return { x: (cx - app.panX) / app.zoom, y: (cy - app.panY) / app.zoom };
  }

  function fitToWindow(userAction = true) {
    if (userAction) markManualViewChange();
    if (!app.previewImg || app.fullWidth <= 0) {
      redraw();
      return;
    }
    const { w, h } = getCanvasCssSize();
    const pad = 24;
    const sx = Math.max(0.02, (w - pad * 2) / app.fullWidth);
    const sy = Math.max(0.02, (h - pad * 2) / app.fullHeight);
    app.zoom = Math.min(sx, sy);
    app.panX = (w - app.fullWidth * app.zoom) / 2;
    app.panY = (h - app.fullHeight * app.zoom) / 2;
    app.autoFit = true;
    els.zoomReadout.textContent = `${Math.round(app.zoom * 100)}%`;
    redraw();
  }

  function zoomTo100() {
    if (!app.previewImg) return;
    markManualViewChange();
    const { w, h } = getCanvasCssSize();
    app.zoom = 1;
    app.panX = (w - app.fullWidth) / 2;
    app.panY = (h - app.fullHeight) / 2;
    app.autoFit = false;
    els.zoomReadout.textContent = "100%";
    redraw();
  }

  function panBy(dx, dy) {
    if (!app.previewImg) return;
    markManualViewChange();
    app.panX += dx;
    app.panY += dy;
    app.autoFit = false;
    redraw();
  }

  function zoomBy(factor, anchorX = null, anchorY = null) {
    if (!app.previewImg) return;
    const { w, h } = getCanvasCssSize();
    const cx = anchorX === null ? w / 2 : anchorX;
    const cy = anchorY === null ? h / 2 : anchorY;
    const oldZoom = app.zoom;
    const newZoom = Math.max(0.02, Math.min(16, oldZoom * factor));
    if (Math.abs(newZoom - oldZoom) < 1e-6) return;
    markManualViewChange();
    const ix = (cx - app.panX) / oldZoom;
    const iy = (cy - app.panY) / oldZoom;
    app.zoom = newZoom;
    app.panX = cx - ix * newZoom;
    app.panY = cy - iy * newZoom;
    app.autoFit = false;
    els.zoomReadout.textContent = `${Math.round(app.zoom * 100)}%`;
    redraw();
  }

  function getHandlesCanvas() {
    if (!app.cropRect) return null;
    const p1 = imgToCanvas(app.cropRect.x, app.cropRect.y);
    const p2 = imgToCanvas(app.cropRect.x + app.cropRect.width, app.cropRect.y + app.cropRect.height);
    const mx = (p1.x + p2.x) / 2;
    const my = (p1.y + p2.y) / 2;
    return {
      nw: { x: p1.x, y: p1.y },
      n: { x: mx, y: p1.y },
      ne: { x: p2.x, y: p1.y },
      e: { x: p2.x, y: my },
      se: { x: p2.x, y: p2.y },
      s: { x: mx, y: p2.y },
      sw: { x: p1.x, y: p2.y },
      w: { x: p1.x, y: my },
      x1: p1.x,
      y1: p1.y,
      x2: p2.x,
      y2: p2.y,
    };
  }

  function hitTest(cx, cy) {
    if (app.spaceHeld) return "pan";
    if (!app.cropRect) return "create";
    const h = getHandlesCanvas();
    for (const name of ["nw", "ne", "se", "sw", "n", "s", "e", "w"]) {
      if (Math.abs(cx - h[name].x) <= HANDLE_HIT_DIST && Math.abs(cy - h[name].y) <= HANDLE_HIT_DIST) {
        return name;
      }
    }
    if (cy >= h.y1 - HANDLE_HIT_DIST && cy <= h.y2 + HANDLE_HIT_DIST) {
      if (Math.abs(cx - h.x1) <= HANDLE_HIT_DIST) return "w";
      if (Math.abs(cx - h.x2) <= HANDLE_HIT_DIST) return "e";
    }
    if (cx >= h.x1 - HANDLE_HIT_DIST && cx <= h.x2 + HANDLE_HIT_DIST) {
      if (Math.abs(cy - h.y1) <= HANDLE_HIT_DIST) return "n";
      if (Math.abs(cy - h.y2) <= HANDLE_HIT_DIST) return "s";
    }
    if (cx > h.x1 && cx < h.x2 && cy > h.y1 && cy < h.y2) return "move";
    return "create";
  }

  function redraw() {
    const { w, h } = getCanvasCssSize();
    ctx.clearRect(0, 0, w, h);

    const drawable = getDrawablePreview();
    if (!drawable || app.fullWidth <= 0) return;

    const ix0 = app.panX;
    const iy0 = app.panY;
    const iw = app.fullWidth * app.zoom;
    const ih = app.fullHeight * app.zoom;

    ctx.imageSmoothingEnabled = app.zoom < 3;
    ctx.drawImage(drawable, ix0, iy0, iw, ih);

    // Subtle full image frame
    ctx.strokeStyle = "#30363d";
    ctx.lineWidth = 1;
    ctx.strokeRect(ix0 + 0.5, iy0 + 0.5, iw, ih);

    if (!app.cropRect) return;

    const hc = getHandlesCanvas();
    const bw = hc.x2 - hc.x1;
    const bh = hc.y2 - hc.y1;

    // Darkened semi-transparent mask outside crop box
    ctx.fillStyle = "rgba(8, 10, 14, 0.62)";
    // Top
    ctx.fillRect(ix0, iy0, iw, Math.max(0, hc.y1 - iy0));
    // Bottom
    ctx.fillRect(ix0, hc.y2, iw, Math.max(0, iy0 + ih - hc.y2));
    // Left
    ctx.fillRect(ix0, hc.y1, Math.max(0, hc.x1 - ix0), bh);
    // Right
    ctx.fillRect(hc.x2, hc.y1, Math.max(0, ix0 + iw - hc.x2), bh);

    // Rule-of-thirds guides
    if (bw >= 36 && bh >= 36) {
      ctx.save();
      ctx.strokeStyle = "rgba(255, 255, 255, 0.45)";
      ctx.lineWidth = 1;
      ctx.setLineDash([4, 4]);
      for (const f of [1 / 3, 2 / 3]) {
        ctx.beginPath();
        ctx.moveTo(hc.x1 + bw * f, hc.y1);
        ctx.lineTo(hc.x1 + bw * f, hc.y2);
        ctx.stroke();

        ctx.beginPath();
        ctx.moveTo(hc.x1, hc.y1 + bh * f);
        ctx.lineTo(hc.x2, hc.y1 + bh * f);
        ctx.stroke();
      }
      ctx.restore();
    }

    // Crop border
    ctx.strokeStyle = "#090b0f";
    ctx.lineWidth = 3;
    ctx.strokeRect(hc.x1, hc.y1, bw, bh);
    ctx.strokeStyle = "#38bdf8";
    ctx.lineWidth = 1.75;
    ctx.strokeRect(hc.x1, hc.y1, bw, bh);

    // 8 Handles
    for (const name of ["nw", "n", "ne", "e", "se", "s", "sw", "w"]) {
      const pt = hc[name];
      const r = name.length === 2 ? HANDLE_RADIUS : HANDLE_RADIUS - 1;
      ctx.fillStyle = "#f8fafc";
      ctx.strokeStyle = "#0284c7";
      ctx.lineWidth = 2;
      ctx.fillRect(pt.x - r, pt.y - r, r * 2, r * 2);
      ctx.strokeRect(pt.x - r, pt.y - r, r * 2, r * 2);
    }

    // Floating dimension badge
    const badge = `${app.cropRect.width} × ${app.cropRect.height} px`;
    ctx.font = "bold 11px Segoe UI, sans-serif";
    const textW = ctx.measureText(badge).width;
    const pillW = textW + 14;
    const pillH = 22;
    const pillX = Math.max(8, Math.min(w - pillW - 8, (hc.x1 + hc.x2 - pillW) / 2));
    const pillY = hc.y1 >= 30 ? hc.y1 - pillH - 6 : hc.y1 + 8;

    ctx.fillStyle = "rgba(12, 74, 110, 0.92)";
    ctx.strokeStyle = "#38bdf8";
    ctx.lineWidth = 1;
    ctx.beginPath();
    ctx.roundRect(pillX, pillY, pillW, pillH, 5);
    ctx.fill();
    ctx.stroke();

    ctx.fillStyle = "#f8fafc";
    ctx.textAlign = "center";
    ctx.textBaseline = "middle";
    ctx.fillText(badge, pillX + pillW / 2, pillY + pillH / 2);
  }

  // Canvas pointer events
  function getCanvasPos(e) {
    const r = els.canvas.getBoundingClientRect();
    return { x: e.clientX - r.left, y: e.clientY - r.top };
  }

  els.canvas.addEventListener("contextmenu", (e) => e.preventDefault());

  els.canvas.addEventListener("pointerdown", (e) => {
    if (!app.previewImg) return;
    els.canvas.setPointerCapture(e.pointerId);
    const pt = getCanvasPos(e);
    const isPanBtn = e.button === 1 || e.button === 2 || app.spaceHeld;
    app.dragMode = isPanBtn ? "pan" : hitTest(pt.x, pt.y);
    app.dragStartCanvas = pt;
    app.dragStartImg = canvasToImg(pt.x, pt.y);
    app.dragOrigRect = app.cropRect ? { ...app.cropRect } : null;
    app.dragOrigPan = { x: app.panX, y: app.panY };
    els.canvas.style.cursor = app.dragMode === "pan" ? "grabbing" : CURSORS[app.dragMode];
  });

  els.canvas.addEventListener("pointermove", (e) => {
    if (!app.previewImg) return;
    const pt = getCanvasPos(e);
    if (!app.dragMode) {
      const m = hitTest(pt.x, pt.y);
      els.canvas.style.cursor = CURSORS[m] || "crosshair";
      return;
    }

    if (app.dragMode === "pan") {
      markManualViewChange();
      app.panX = app.dragOrigPan.x + (pt.x - app.dragStartCanvas.x);
      app.panY = app.dragOrigPan.y + (pt.y - app.dragStartCanvas.y);
      app.autoFit = false;
      redraw();
      return;
    }

    const cur = canvasToImg(pt.x, pt.y);
    let curX = Math.max(0, Math.min(cur.x, app.fullWidth));
    let curY = Math.max(0, Math.min(cur.y, app.fullHeight));
    const ratio = getActiveAspectRatio(e.shiftKey);

    if (app.dragMode === "create") {
      const sx = Math.max(0, Math.min(app.dragStartImg.x, app.fullWidth));
      const sy = Math.max(0, Math.min(app.dragStartImg.y, app.fullHeight));
      let dx = curX - sx;
      let dy = curY - sy;
      if (ratio !== null && (Math.abs(dx) > 0 || Math.abs(dy) > 0)) {
        const signX = dx >= 0 ? 1 : -1;
        const signY = dy >= 0 ? 1 : -1;
        if (Math.abs(dx) / ratio >= Math.abs(dy)) {
          dy = signY * (Math.abs(dx) / ratio);
        } else {
          dx = signX * (Math.abs(dy) * ratio);
        }
        curX = Math.max(0, Math.min(sx + dx, app.fullWidth));
        curY = Math.max(0, Math.min(sy + dy, app.fullHeight));
        let wc = Math.abs(curX - sx);
        let hc = Math.abs(curY - sy);
        if (hc > 0 && wc / hc > ratio) wc = hc * ratio;
        else if (wc > 0) hc = wc / ratio;
        curX = sx + (curX >= sx ? 1 : -1) * wc;
        curY = sy + (curY >= sy ? 1 : -1) * hc;
      }
      const x0 = Math.round(Math.min(sx, curX));
      const y0 = Math.round(Math.min(sy, curY));
      const x1 = Math.round(Math.max(sx, curX));
      const y1 = Math.round(Math.max(sy, curY));
      if (x1 - x0 >= 2 && y1 - y0 >= 2) {
        setCropRect({ x: x0, y: y0, width: x1 - x0, height: y1 - y0 }, false);
      }
      return;
    }

    if (!app.dragOrigRect) return;
    const o = app.dragOrigRect;

    if (app.dragMode === "move") {
      const dx = curX - app.dragStartImg.x;
      const dy = curY - app.dragStartImg.y;
      const nx = Math.round(Math.max(0, Math.min(o.x + dx, app.fullWidth - o.width)));
      const ny = Math.round(Math.max(0, Math.min(o.y + dy, app.fullHeight - o.height)));
      setCropRect({ x: nx, y: ny, width: o.width, height: o.height }, false);
      return;
    }

    // Handle resize
    let x0 = o.x;
    let y0 = o.y;
    let x1 = o.x + o.width;
    let y1 = o.y + o.height;
    const mode = app.dragMode;
    if (mode.includes("w")) x0 = Math.min(curX, x1 - 2);
    if (mode.includes("e")) x1 = Math.max(curX, x0 + 2);
    if (mode.includes("n")) y0 = Math.min(curY, y1 - 2);
    if (mode.includes("s")) y1 = Math.max(curY, y0 + 2);

    if (ratio !== null) {
      let w = Math.max(2, x1 - x0);
      let h = Math.max(2, y1 - y0);
      if (mode === "n" || mode === "s") {
        w = h * ratio;
        const cx = (x0 + x1) / 2;
        x0 = cx - w / 2;
        x1 = cx + w / 2;
      } else if (mode === "e" || mode === "w") {
        h = w / ratio;
        const cy = (y0 + y1) / 2;
        y0 = cy - h / 2;
        y1 = cy + h / 2;
      } else {
        if (w / h > ratio) h = w / ratio;
        else w = h * ratio;
        if (mode.includes("w")) x0 = x1 - w; else x1 = x0 + w;
        if (mode.includes("n")) y0 = y1 - h; else y1 = y0 + h;
      }
      x0 = Math.max(0, x0);
      y0 = Math.max(0, y0);
      x1 = Math.min(app.fullWidth, x1);
      y1 = Math.min(app.fullHeight, y1);
    }

    setCropRect(
      {
        x: Math.round(x0),
        y: Math.round(y0),
        width: Math.max(2, Math.round(x1 - x0)),
        height: Math.max(2, Math.round(y1 - y0)),
      },
      false
    );
  });

  els.canvas.addEventListener("pointerup", () => {
    const mode = app.dragMode;
    const wasEditing = mode && mode !== "pan";
    app.dragMode = null;
    if (wasEditing) {
      setCropRect(app.cropRect, true);
      if (mode === "create" && app.cropRect && !rectsEqual(app.cropRect, app.dragOrigRect)) {
        app.preCreateView = {
          zoom: app.zoom,
          panX: app.panX,
          panY: app.panY,
          autoFit: app.autoFit,
        };
        app.preCreateCropSnapshot = app.dragOrigRect ? { ...app.dragOrigRect } : null;
        app.viewDirtySinceAutoZoom = false;
        zoomToCrop(app.cropRect);
      }
    }
    els.canvas.style.cursor = app.spaceHeld ? "grab" : "crosshair";
  });

  els.canvas.addEventListener(
    "wheel",
    (e) => {
      e.preventDefault();
      // Windows browsers swap Shift+Wheel into deltaX; pick dominant axis
      const rawDelta = Math.abs(e.deltaY) >= Math.abs(e.deltaX) ? e.deltaY : e.deltaX;
      if (e.ctrlKey && e.altKey) {
        if (rawDelta !== 0) stepFile(rawDelta < 0 ? -1 : 1);
        return;
      }
      if (e.shiftKey && !e.ctrlKey && !e.altKey) {
        panBy(rawDelta < 0 ? 70 : -70, 0);
        return;
      }
      if (e.altKey && !e.ctrlKey) {
        panBy(0, rawDelta < 0 ? 70 : -70);
        return;
      }
      const pt = getCanvasPos(e);
      zoomBy(rawDelta < 0 ? 1.15 : 1 / 1.15, pt.x, pt.y);
    },
    { passive: false }
  );

  // Also allow Ctrl+Alt+Wheel anywhere in the window to switch photos
  window.addEventListener(
    "wheel",
    (e) => {
      if (e.target === els.canvas) return;
      if (e.ctrlKey && e.altKey) {
        e.preventDefault();
        const rawDelta = Math.abs(e.deltaY) >= Math.abs(e.deltaX) ? e.deltaY : e.deltaX;
        if (rawDelta !== 0) stepFile(rawDelta < 0 ? -1 : 1);
      }
    },
    { passive: false }
  );

  // API helpers
  async function apiJson(url, options = {}) {
    const res = await fetch(url, {
      headers: { "Content-Type": "application/json" },
      ...options,
    });
    const data = await res.json();
    if (!res.ok) {
      const err = new Error(data.error || `HTTP ${res.status}`);
      err.data = data;
      err.status = res.status;
      throw err;
    }
    return data;
  }

  function isLocalhostClient() {
    const params = new URLSearchParams(window.location.search);
    if (params.get("remote") === "1") return false;
    if (params.get("remote") === "0") return true;
    const host = (window.location.hostname || "").toLowerCase();
    return host === "localhost" || host === "127.0.0.1" || host === "::1" || host === "[::1]";
  }

  function lruSet(map, key, value, maxSize) {
    if (map.has(key)) map.delete(key);
    map.set(key, value);
    while (map.size > maxSize) {
      const oldestKey = map.keys().next().value;
      map.delete(oldestKey);
    }
  }

  function lruGet(map, key) {
    if (!map.has(key)) return null;
    const val = map.get(key);
    map.delete(key);
    map.set(key, val);
    return val;
  }

  function fileVersionTag(filename) {
    const entry = app.fileByName.get(filename);
    return entry ? `${entry.mtime_ns || 0}-${entry.size || 0}` : "0";
  }

  function previewUrl(filename, tier) {
    const v = fileVersionTag(filename);
    const dim = tier === "thumb" ? 640 : (app.previewMaxDim || 2048);
    return `/api/files/${encodeURIComponent(filename)}/preview?tier=${tier}&max_dim=${dim}&v=${encodeURIComponent(v)}`;
  }

  function fetchFileInfoCached(filename, forceRefresh = false, signal = null) {
    const key = `${app.workDir}|${filename}|${fileVersionTag(filename)}`;
    if (!forceRefresh) {
      const cached = lruGet(app.infoCache, key);
      if (cached) return Promise.resolve(cached);
    }
    const inflightKey = `info|${key}`;
    if (!forceRefresh && !signal && app.inflightLoads.has(inflightKey)) {
      return app.inflightLoads.get(inflightKey);
    }
    const fetchOpts = signal ? { signal } : {};
    const p = apiJson(`/api/files/${encodeURIComponent(filename)}/info`, fetchOpts)
      .then((payload) => {
        lruSet(app.infoCache, key, payload, 64);
        return payload;
      })
      .finally(() => {
        if (!signal) app.inflightLoads.delete(inflightKey);
      });
    if (!signal) app.inflightLoads.set(inflightKey, p);
    return p;
  }

  function loadImageTierCached(filename, tier) {
    const v = fileVersionTag(filename);
    const cacheMap = tier === "thumb" ? app.thumbImgCache : app.fullImgCache;
    const maxItems = tier === "thumb" ? 48 : 16;
    const key = `${app.workDir}|${filename}|${v}`;
    const cached = lruGet(cacheMap, key);
    if (cached) return Promise.resolve(cached);

    const inflightKey = `img|${tier}|${key}`;
    if (app.inflightLoads.has(inflightKey)) {
      return app.inflightLoads.get(inflightKey);
    }

    const p = new Promise((resolve, reject) => {
      const img = new Image();
      img.decoding = "async";
      img.onload = () => {
        lruSet(cacheMap, key, img, maxItems);
        resolve(img);
      };
      img.onerror = () => reject(new Error(`Failed to decode ${tier} preview for ${filename}`));
      img.src = previewUrl(filename, tier);
    }).finally(() => {
      app.inflightLoads.delete(inflightKey);
    });

    app.inflightLoads.set(inflightKey, p);
    return p;
  }

  // Preload previous 2 + next 5 photos (closest forward first: +1, +2, -1, +3, +4, +5, -2).
  // Remote clients preload lightweight thumbnails only; localhost preloads full previews.
  // Uses gentle sequential concurrency (1 at a time) + short settle delay to avoid HDD head thrashing.
  function schedulePreloadWindow(centerIdx) {
    app.preloadSession += 1;
    const session = app.preloadSession;
    if (app.preloadDelayTimer !== null) {
      clearTimeout(app.preloadDelayTimer);
      app.preloadDelayTimer = null;
    }
    const offsets = [1, 2, -1, 3, 4, 5, -2];
    const preloadTier = app.isRemote ? "thumb" : "full";
    const tasks = [];

    for (const off of offsets) {
      const idx = centerIdx + off;
      if (idx < 0 || idx >= app.filteredFiles.length) continue;
      const fname = app.filteredFiles[idx].name;
      tasks.push({ fname, tier: preloadTier, session });
    }

    app.preloadPending = tasks;
    app.preloadDelayTimer = setTimeout(() => {
      app.preloadDelayTimer = null;
      if (session === app.preloadSession) {
        pumpPreloadQueue();
      }
    }, 120);
  }

  function pumpPreloadQueue() {
    const MAX_CONCURRENT = 1;
    while (app.preloadActive < MAX_CONCURRENT && app.preloadPending.length > 0) {
      const task = app.preloadPending.shift();
      if (!task || task.session !== app.preloadSession) continue;

      app.preloadActive += 1;
      fetchFileInfoCached(task.fname)
        .catch(() => null)
        .then(() => {
          if (task.session !== app.preloadSession) return null;
          return loadImageTierCached(task.fname, task.tier).catch(() => null);
        })
        .finally(() => {
          app.preloadActive = Math.max(0, app.preloadActive - 1);
          if (task.session === app.preloadSession) {
            pumpPreloadQueue();
          }
        });
    }
  }

  function applyStatePayload(data, selectFirst = false) {
    const workDirChanged = app.workDir && app.workDir !== data.work_dir;
    app.workDir = data.work_dir;
    app.outputDir = data.output_dir;
    if (typeof data.sync_output_dir === "boolean") {
      app.syncOutputDir = data.sync_output_dir;
    }
    app.mode = data.mode;
    app.previewMaxDim = data.preview_max_dim || 2048;
    app.isRemote = !isLocalhostClient() || !!data.is_remote;
    if (workDirChanged) {
      app.infoCache.clear();
      app.thumbImgCache.clear();
      app.fullImgCache.clear();
      app.preloadSession += 1;
      app.preloadPending = [];
    }
    if (data.dng_save) {
      app.dngSave = { ...app.dngSave, ...data.dng_save };
      els.optLosslessComp.checked = !!app.dngSave.lossless_compression;
      els.optFastLoad.checked = !!app.dngSave.embed_fast_load_data;
      els.optJpegPreview.value = app.dngSave.jpeg_preview || "full";
      els.optHdrMode.value = app.dngSave.hdr_enabled === false ? "off" : (app.dngSave.hdr_mode || "full");
      const ev = Number(app.dngSave.exposure || 0);
      els.optExposure.value = ev;
      els.exposureReadout.textContent = formatEv(ev);
    }
    app.files = data.files || [];
    app.fileByName = new Map();
    for (const f of app.files) {
      app.fileByName.set(f.name, f);
    }

    els.inputWorkDir.value = app.workDir;
    els.inputOutputDir.value = app.outputDir;
    els.optSyncOutput.checked = !!app.syncOutputDir;
    updateModeButtons();

    if (data.capabilities) {
      const c = data.capabilities;
      const netTag = app.isRemote ? "Remote (Thumb→HD)" : "Local";
      els.codecStatus.textContent =
        `${netTag} · Adobe DNG Conv=${c.adobe_dng_converter ? "OK" : "Builtin"} · ` +
        `imagecodecs=${c.imagecodecs ? "OK" : "NO"} · rawpy=${c.rawpy ? "OK" : "NO"}`;
    }
    if (data.queue) {
      updateQueueUi(data.queue, false);
    }

    renderFileList();

    if (app.filteredFiles.length === 0) {
      app.currentIndex = -1;
      app.currentFilename = null;
      app.currentInfo = null;
      app.previewImg = null;
      app.fullWidth = 0;
      app.fullHeight = 0;
      setCropRect(null, false);
      renderInfoCard(null, null);
      setOverlayMsg(`No .dng files found in:\n${app.workDir}\n\nClick "Browse…" (Ctrl+O) to switch working folder.`);
      setStatus(`No .dng files in ${app.workDir}`);
      redraw();
      return;
    }

    if (selectFirst || !app.currentFilename || !app.fileIndexByName.has(app.currentFilename)) {
      selectFileByIndex(0);
    } else {
      app.currentIndex = app.fileIndexByName.get(app.currentFilename);
    }
  }

  function buildFileListRow(f) {
    const li = document.createElement("li");
    li.className = "file-item" + (f.name === app.currentFilename ? " active" : "");
    li.dataset.filename = f.name;

    const nameSpan = document.createElement("span");
    nameSpan.className = "file-item-name";
    nameSpan.textContent = f.name;
    nameSpan.title = f.name;
    li.appendChild(nameSpan);

    const badgesWrap = document.createElement("span");
    badgesWrap.className = "file-item-badges";
    li.appendChild(badgesWrap);

    syncFileRowBadges(li, f);
    return li;
  }

  function syncFileRowBadges(li, f) {
    const badgesWrap = li.querySelector(".file-item-badges");
    if (!badgesWrap) return;
    badgesWrap.textContent = "";

    const hasCrop = app.rememberedCrops.get(cropMemoryKey(f.name)) != null;
    if (hasCrop) {
      const cropMark = document.createElement("span");
      cropMark.className = "file-item-crop-mark";
      cropMark.textContent = "✂";
      cropMark.title = "Has remembered crop region";
      badgesWrap.appendChild(cropMark);
    }

    if (f.saved_count > 0) {
      const badge = document.createElement("span");
      badge.className = "file-item-badge";
      badge.textContent = `✓ ${f.saved_count}`;
      badgesWrap.appendChild(badge);
    }
  }

  function updateFileListRow(filename) {
    const li = app.fileRowByName.get(filename);
    const f = app.fileByName.get(filename);
    if (!li || !f) return;
    syncFileRowBadges(li, f);
  }

  function updateActiveFileHighlight(prevFilename, nextFilename) {
    if (prevFilename && prevFilename !== nextFilename) {
      const prevLi = app.fileRowByName.get(prevFilename);
      if (prevLi) prevLi.classList.remove("active");
    }
    if (nextFilename) {
      const nextLi = app.fileRowByName.get(nextFilename);
      if (nextLi) {
        nextLi.classList.add("active");
        nextLi.scrollIntoView({ block: "nearest" });
      }
    }
  }

  function renderFileList() {
    const query = els.fileFilter.value.trim().toLowerCase();
    app.filteredFiles = query
      ? app.files.filter((f) => f.name.toLowerCase().includes(query))
      : [...app.files];

    app.fileIndexByName = new Map();
    app.fileRowByName = new Map();
    els.fileCountLabel.textContent = `DNG Files (${app.filteredFiles.length})`;

    const frag = document.createDocumentFragment();
    for (let idx = 0; idx < app.filteredFiles.length; idx++) {
      const f = app.filteredFiles[idx];
      app.fileIndexByName.set(f.name, idx);
      const li = buildFileListRow(f);
      app.fileRowByName.set(f.name, li);
      frag.appendChild(li);
    }
    els.fileList.textContent = "";
    els.fileList.appendChild(frag);
  }

  // Event delegation: 1 click listener for hundreds/thousands of file rows
  els.fileList.addEventListener("click", (e) => {
    const li = e.target.closest("li.file-item");
    if (!li || !li.dataset.filename) return;
    const idx = app.fileIndexByName.get(li.dataset.filename);
    if (typeof idx === "number") {
      selectFileByIndex(idx);
    }
  });

  function renderInfoCard(info, nextName) {
    els.hdrBadges.innerHTML = "";
    if (!info) {
      els.metaDims.textContent = "Dimensions: —";
      els.metaFmt.textContent = "Format: —";
      els.metaComp.textContent = "Compression: —";
      els.nextOutputPreview.textContent = "Next save: —";
      return;
    }

    els.metaDims.textContent =
      `Display: ${info.display_width}×${info.display_height} (Raw: ${info.raw_width}×${info.raw_height})`;
    els.metaFmt.textContent =
      `Format: ${info.photometric_name} · ${info.bits_per_sample.join("/")}-bit ${info.sample_format_name}`;
    els.metaComp.textContent =
      `Compression: ${info.compression_name} · ${formatSize(info.file_size)}`;

    const badges = info.hdr_info?.summary_badges || [];
    if (badges.length > 0) {
      badges.forEach((b) => {
        const pill = document.createElement("span");
        pill.className = "hdr-pill";
        pill.textContent = `HDR: ${b}`;
        els.hdrBadges.appendChild(pill);
      });
    } else {
      const pill = document.createElement("span");
      pill.className = "hdr-pill sdr";
      pill.textContent = "Lossless RAW / Full Dynamic Range";
      els.hdrBadges.appendChild(pill);
    }

    const folderLeaf = app.outputDir.split(/[\\/]/).filter(Boolean).pop() || "crop";
    els.nextOutputPreview.textContent = nextName ? `Next save: ${folderLeaf}/${nextName}` : "Next save: —";
  }

  async function selectFileByIndex(idx) {
    if (idx < 0 || idx >= app.filteredFiles.length) return;
    const prevFilename = app.currentFilename;
    // Save outgoing image's crop selection before navigating away
    if (prevFilename && app.fullWidth > 0) {
      const key = cropMemoryKey(prevFilename);
      const hadBefore = app.rememberedCrops.get(key) != null;
      app.rememberedCrops.set(key, app.cropRect ? { ...app.cropRect } : null);
      if (hadBefore !== (app.cropRect != null)) {
        updateFileListRow(prevFilename);
      }
    }

    if (app.activeInfoAbort) {
      app.activeInfoAbort.abort();
      app.activeInfoAbort = null;
    }

    app.navToken += 1;
    const myNavToken = app.navToken;
    app.currentIndex = idx;
    const filename = app.filteredFiles[idx].name;
    app.currentFilename = filename;
    app.undoStack = [];
    app.lastCommittedCrop = null;
    app.cropRect = null;
    app.preCreateView = null;
    app.preCreateCropSnapshot = null;
    app.viewDirtySinceAutoZoom = false;
    syncCoordInputs();
    updateActiveFileHighlight(prevFilename, filename);

    // Pause background preloads while the actively selected image loads
    app.preloadSession += 1;
    app.preloadPending = [];
    if (app.preloadDelayTimer !== null) {
      clearTimeout(app.preloadDelayTimer);
      app.preloadDelayTimer = null;
    }

    const verKey = `${app.workDir}|${filename}|${fileVersionTag(filename)}`;
    const hasCachedFull = app.fullImgCache.has(verKey);
    const hasCachedThumb = app.thumbImgCache.has(verKey);
    if (!hasCachedFull && !hasCachedThumb) {
      setOverlayMsg(`Loading ${filename}…`);
      setStatus(`Loading ${filename}…`);
    }

    const infoController = new AbortController();
    app.activeInfoAbort = infoController;

    try {
      const infoPayload = await fetchFileInfoCached(filename, false, infoController.signal);
      if (app.navToken !== myNavToken || app.currentFilename !== filename) return;
      app.currentInfo = infoPayload.info;
      app.fullWidth = infoPayload.info.display_width;
      app.fullHeight = infoPayload.info.display_height;
      renderInfoCard(infoPayload.info, infoPayload.next_output_name);

      // Restore remembered crop region for this photo if one exists
      const savedCrop = app.rememberedCrops.get(cropMemoryKey(filename)) || null;
      if (savedCrop) {
        app.cropRect = clampRect(savedCrop);
        app.lastCommittedCrop = app.cropRect ? { ...app.cropRect } : null;
        syncCoordInputs();
      }
      const note = app.cropRect ? " (restored previous crop)" : " — Drag on image to crop";

      // Fast path: full preview is already cached in memory (0 ms!)
      const cachedFull = lruGet(app.fullImgCache, verKey);
      if (cachedFull) {
        app.previewImg = cachedFull;
        setOverlayMsg("");
        fitToWindow(false);
        setStatus(
          `Loaded ${filename} (${app.fullWidth}×${app.fullHeight}, ${formatSize(infoPayload.info.file_size)})${note}`
        );
        schedulePreloadWindow(idx);
        return;
      }

      // Remote access (non-localhost): display lightweight thumbnail first, then upgrade to HD
      if (app.isRemote) {
        let showedThumb = false;
        try {
          const thumbImg = await loadImageTierCached(filename, "thumb");
          if (app.navToken !== myNavToken || app.currentFilename !== filename) return;
          app.previewImg = thumbImg;
          setOverlayMsg("");
          fitToWindow(false);
          showedThumb = true;
          setStatus(
            `Preview thumbnail ${filename} (${app.fullWidth}×${app.fullHeight}) — Loading HD…`
          );
        } catch (_thumbErr) {
          // Fall through directly to full preview
        }

        // Now fetch full-resolution preview for this selected photo and hot-swap seamlessly
        const fullImg = await loadImageTierCached(filename, "full");
        if (app.navToken !== myNavToken || app.currentFilename !== filename) return;
        app.previewImg = fullImg;
        setOverlayMsg("");
        if (showedThumb) {
          // Preserve user's current zoom, pan, and crop selection during HD upgrade!
          redraw();
        } else {
          fitToWindow(false);
        }
        setStatus(
          `Loaded HD ${filename} (${app.fullWidth}×${app.fullHeight}, ${formatSize(infoPayload.info.file_size)})${note}`
        );
        schedulePreloadWindow(idx);
        return;
      }

      // Localhost access: load full preview directly, then preload [-2..+5] full previews
      const fullImg = await loadImageTierCached(filename, "full");
      if (app.navToken !== myNavToken || app.currentFilename !== filename) return;
      app.previewImg = fullImg;
      setOverlayMsg("");
      fitToWindow(false);
      setStatus(
        `Loaded ${filename} (${app.fullWidth}×${app.fullHeight}, ${formatSize(infoPayload.info.file_size)})${note}`
      );
      schedulePreloadWindow(idx);
    } catch (err) {
      if (err && err.name === "AbortError") return;
      if (app.navToken !== myNavToken) return;
      setOverlayMsg(`Error loading ${filename}:\n${err.message}`);
      setStatus(`Error: ${err.message}`);
    }
  }

  function stepFile(delta) {
    if (app.filteredFiles.length === 0) return;
    const nextIdx = Math.max(0, Math.min(app.filteredFiles.length - 1, app.currentIndex + delta));
    if (nextIdx !== app.currentIndex) {
      selectFileByIndex(nextIdx);
    }
  }

  function updateModeButtons() {
    els.modeSwitch.querySelectorAll(".seg-btn").forEach((btn) => {
      btn.classList.toggle("active", btn.dataset.mode === app.mode);
    });
  }

  async function setMode(newMode) {
    app.mode = newMode;
    updateModeButtons();
    try {
      await apiJson("/api/config", {
        method: "POST",
        body: JSON.stringify({ mode: newMode }),
      });
      setStatus(
        `Lossless mode: ${newMode === "physical" ? "Physical Pixels" : "DNG Metadata"}`
      );
    } catch (err) {
      showToast(err.message, "error");
    }
  }

  function updateQueueUi(queueSnap, emitToasts = true) {
    if (!queueSnap) return;
    app.queuePending = queueSnap.pending_count || 0;
    if (app.queuePending > 0) {
      const activeName = queueSnap.active_job ? ` (${queueSnap.active_job.filename})` : "";
      els.queueBadge.textContent = `Queue: ${app.queuePending} pending${activeName}`;
      els.queueBadge.className = "queue-badge busy";
      ensureQueuePolling();
    } else {
      els.queueBadge.textContent = "Queue: Idle";
      els.queueBadge.className = "queue-badge idle";
      stopQueuePolling();
    }

    const recent = queueSnap.recent_jobs || [];
    let currentFileFinished = false;
    for (const job of recent) {
      if (app.seenFinishedJobIds.has(job.job_id)) continue;
      app.seenFinishedJobIds.add(job.job_id);
      if (!emitToasts) continue;

      if (job.status === "done" && job.result) {
        const res = job.result;
        const hdrNote =
          res.preserved_hdr_features && res.preserved_hdr_features.length > 0
            ? ` · HDR: ${res.preserved_hdr_features.slice(0, 2).join(", ")}`
            : "";
        const msg = `Saved ${res.output_filename} (${formatSize(res.output_file_size)}, ${res.mode_used})${hdrNote}`;
        setStatus(msg);
        showToast(msg, "success");
        if (job.filename === app.currentFilename) {
          currentFileFinished = true;
        }
      } else if (job.status === "failed") {
        const msg = `Save failed (${job.filename}): ${job.error}`;
        setStatus(msg);
        showToast(msg, "error", 5000);
      }
    }

    if (currentFileFinished && app.currentFilename) {
      fetchFileInfoCached(app.currentFilename, true)
        .then((infoPayload) => {
          if (app.currentFilename === infoPayload.info.filename) {
            renderInfoCard(infoPayload.info, infoPayload.next_output_name);
          }
        })
        .catch(() => {});
    }
  }

  function ensureQueuePolling() {
    if (app.queuePollTimer !== null) return;
    app.queuePollTimer = setInterval(async () => {
      try {
        const data = await apiJson("/api/queue");
        if (data.saved_counts) {
          for (const [fname, newCnt] of Object.entries(data.saved_counts)) {
            const entry = app.fileByName.get(fname);
            if (entry && entry.saved_count !== newCnt) {
              entry.saved_count = newCnt;
              updateFileListRow(fname);
            }
          }
        }
        updateQueueUi(data.queue, true);
      } catch (_err) {
        // Retry on next tick
      }
    }, 450);
  }

  function stopQueuePolling() {
    if (app.queuePollTimer !== null) {
      clearInterval(app.queuePollTimer);
      app.queuePollTimer = null;
    }
  }

  async function saveCurrentCrop(advanceNext = false, overrideMode = null) {
    if (!app.currentFilename) return;
    if (!app.cropRect) {
      showToast("Drag on the image to draw a crop region first (or press A for full image).", "info");
      return;
    }

    const useMode = overrideMode || app.mode;
    const startNavToken = app.navToken;
    const srcFilename = app.currentFilename;
    const rectSnapshot = { ...app.cropRect };
    const saveOptsSnapshot = { ...app.dngSave, ...readDngSaveOptionsFromUi() };

    if (
      useMode === "physical" &&
      app.currentInfo &&
      app.currentInfo.physical_crop_supported === false
    ) {
      const ok = window.confirm(
        `${app.currentInfo.physical_crop_reason || "Physical mode unavailable."}\n\n` +
          "Save this file using DNG Metadata Lossless Crop instead?"
      );
      if (!ok) return;
      return saveCurrentCrop(advanceNext, "metadata");
    }

    rememberCurrentCrop(rectSnapshot);

    // Enqueue asynchronously — zero waiting!
    app.inFlightEnqueues += 1;
    const enqueuePromise = apiJson("/api/crop/enqueue", {
      method: "POST",
      body: JSON.stringify({
        filename: srcFilename,
        rect: rectSnapshot,
        mode: useMode,
        dng_save: saveOptsSnapshot,
      }),
    });

    // Save & Next advances immediately without waiting, ONLY if user hasn't navigated away
    if (
      advanceNext &&
      app.navToken === startNavToken &&
      app.currentFilename === srcFilename &&
      app.currentIndex + 1 < app.filteredFiles.length
    ) {
      stepFile(1);
    }

    try {
      const payload = await enqueuePromise;
      setStatus(
        `Queued #${payload.job.job_id}: ${srcFilename} (${useMode}) — ${payload.queue.pending_count} pending`
      );
      updateQueueUi(payload.queue, true);
    } catch (err) {
      setStatus(`Enqueue failed: ${err.message}`);
      showToast(`Enqueue failed: ${err.message}`, "error", 5000);
    } finally {
      app.inFlightEnqueues = Math.max(0, app.inFlightEnqueues - 1);
    }
  }

  // Warn user before closing/reloading tab if background save queue is active
  window.addEventListener("beforeunload", (e) => {
    if (app.queuePending > 0 || app.inFlightEnqueues > 0) {
      e.preventDefault();
      e.returnValue = "";
    }
  });

  // Directory browser modal
  async function openDirModal(target) {
    app.dirModalTarget = target;
    els.dirModalTitle.textContent =
      target === "work" ? "Select Working Directory (.dng photos)" : "Select Output Save Folder";
    els.dirModal.classList.remove("hidden");
    const initial = target === "work" ? app.workDir : app.outputDir;
    await loadDirModalPath(initial);
  }

  function closeDirModal() {
    els.dirModal.classList.add("hidden");
    app.dirModalTarget = null;
  }

  async function loadDirModalPath(pathStr) {
    try {
      const data = await apiJson(`/api/fs/list?path=${encodeURIComponent(pathStr || "")}`);
      app.dirModalCurrentPath = data.path;
      els.dirModalPath.value = data.path;
      els.dirUpBtn.disabled = !data.parent;
      els.dirUpBtn.dataset.parent = data.parent || "";
      els.dirModalDngCount.textContent = `Contains ${data.dng_count} .dng file(s)`;

      els.dirDrives.innerHTML = "";
      (data.drives || []).forEach((drv) => {
        const btn = document.createElement("button");
        btn.className = "btn btn-sm";
        btn.textContent = drv;
        btn.addEventListener("click", () => loadDirModalPath(drv));
        els.dirDrives.appendChild(btn);
      });

      els.dirModalList.innerHTML = "";
      if (data.subdirs.length === 0) {
        const empty = document.createElement("li");
        empty.className = "meta-line";
        empty.style.padding = "8px";
        empty.textContent = "(No subfolders)";
        els.dirModalList.appendChild(empty);
      } else {
        data.subdirs.forEach((sub) => {
          const li = document.createElement("li");
          li.className = "dir-entry";
          li.textContent = `📁 ${sub.name}`;
          li.addEventListener("click", () => loadDirModalPath(sub.path));
          els.dirModalList.appendChild(li);
        });
      }
    } catch (err) {
      showToast(err.message, "error");
    }
  }

  async function confirmDirModal() {
    const selected = els.dirModalPath.value.trim() || app.dirModalCurrentPath;
    if (!selected) return;
    try {
      const body =
        app.dirModalTarget === "work"
          ? { work_dir: selected }
          : { output_dir: selected, sync_output_dir: false };
      const data = await apiJson("/api/config", {
        method: "POST",
        body: JSON.stringify(body),
      });
      const wasWork = app.dirModalTarget === "work";
      closeDirModal();
      applyStatePayload(data, wasWork);
      if (!wasWork && app.currentFilename) {
        const infoPayload = await fetchFileInfoCached(app.currentFilename, true);
        renderInfoCard(infoPayload.info, infoPayload.next_output_name);
      }
      showToast(
        wasWork ? `Working dir set to ${data.work_dir}` : `Save dir set to ${data.output_dir}`,
        "success"
      );
    } catch (err) {
      showToast(err.message, "error");
    }
  }

  // Event bindings
  els.btnApplyWork.addEventListener("click", async () => {
    try {
      const data = await apiJson("/api/config", {
        method: "POST",
        body: JSON.stringify({ work_dir: els.inputWorkDir.value.trim() }),
      });
      applyStatePayload(data, true);
    } catch (err) {
      showToast(err.message, "error");
      els.inputWorkDir.value = app.workDir;
    }
  });

  els.btnApplyOutput.addEventListener("click", async () => {
    try {
      const data = await apiJson("/api/config", {
        method: "POST",
        body: JSON.stringify({
          output_dir: els.inputOutputDir.value.trim(),
          sync_output_dir: false,
        }),
      });
      applyStatePayload(data, false);
      if (app.currentFilename) {
        const infoPayload = await fetchFileInfoCached(app.currentFilename, true);
        renderInfoCard(infoPayload.info, infoPayload.next_output_name);
      }
      showToast(`Save folder set to ${data.output_dir} (sync off)`, "success");
    } catch (err) {
      showToast(err.message, "error");
    }
  });

  els.optSyncOutput.addEventListener("change", async () => {
    const enabled = !!els.optSyncOutput.checked;
    try {
      const data = await apiJson("/api/config", {
        method: "POST",
        body: JSON.stringify({ sync_output_dir: enabled }),
      });
      applyStatePayload(data, false);
      if (app.currentFilename) {
        const infoPayload = await fetchFileInfoCached(app.currentFilename, true);
        renderInfoCard(infoPayload.info, infoPayload.next_output_name);
      }
      showToast(
        enabled ? `Save folder synced to ${data.output_dir}` : "Save folder sync disabled",
        "info"
      );
    } catch (err) {
      showToast(err.message, "error");
      els.optSyncOutput.checked = !!app.syncOutputDir;
    }
  });

  els.inputWorkDir.addEventListener("keydown", (e) => {
    if (e.key === "Enter") els.btnApplyWork.click();
  });
  els.inputOutputDir.addEventListener("keydown", (e) => {
    if (e.key === "Enter") els.btnApplyOutput.click();
  });

  els.btnBrowseWork.addEventListener("click", () => openDirModal("work"));
  els.btnBrowseOutput.addEventListener("click", () => openDirModal("output"));
  els.dirModalClose.addEventListener("click", closeDirModal);
  els.dirModalCancel.addEventListener("click", closeDirModal);
  els.dirModalSelect.addEventListener("click", confirmDirModal);
  els.dirUpBtn.addEventListener("click", () => {
    if (els.dirUpBtn.dataset.parent) loadDirModalPath(els.dirUpBtn.dataset.parent);
  });
  els.dirGoBtn.addEventListener("click", () => loadDirModalPath(els.dirModalPath.value.trim()));
  els.dirModalPath.addEventListener("keydown", (e) => {
    if (e.key === "Enter") loadDirModalPath(els.dirModalPath.value.trim());
  });

  els.modeSwitch.addEventListener("click", (e) => {
    const btn = e.target.closest(".seg-btn");
    if (btn && btn.dataset.mode) setMode(btn.dataset.mode);
  });

  els.selectAspect.addEventListener("change", () => {
    app.aspectPreset = els.selectAspect.value;
    applyAspectToCurrentRect();
  });

  els.btnSwapAspect.addEventListener("click", () => {
    app.aspectSwapped = !app.aspectSwapped;
    applyAspectToCurrentRect();
  });

  function applyAspectToCurrentRect() {
    const ratio = getActiveAspectRatio(false);
    if (!app.cropRect || ratio === null || app.fullWidth <= 0) return;
    const r = app.cropRect;
    const cx = r.x + r.width / 2;
    const cy = r.y + r.height / 2;
    let w = r.width;
    let h = r.height;
    if (w / Math.max(h, 1) > ratio) w = h * ratio;
    else h = w / ratio;
    w = Math.max(2, Math.min(w, app.fullWidth));
    h = Math.max(2, Math.min(h, app.fullHeight));
    const x = Math.max(0, Math.min(cx - w / 2, app.fullWidth - w));
    const y = Math.max(0, Math.min(cy - h / 2, app.fullHeight - h));
    setCropRect({ x, y, width: w, height: h }, true);
  }

  function readDngSaveOptionsFromUi() {
    const hdrMode = els.optHdrMode.value;
    const ev = Math.max(-5, Math.min(5, Math.round(Number(els.optExposure.value || 0) * 20) / 20));
    return {
      lossless_compression: !!els.optLosslessComp.checked,
      embed_fast_load_data: !!els.optFastLoad.checked,
      jpeg_preview: els.optJpegPreview.value,
      hdr_enabled: hdrMode !== "off",
      hdr_mode: hdrMode,
      exposure: ev,
    };
  }

  async function syncDngSaveOptions(persist = false) {
    app.dngSave = { ...app.dngSave, ...readDngSaveOptionsFromUi() };
    try {
      const data = await apiJson("/api/config", {
        method: "POST",
        body: JSON.stringify({
          dng_save: app.dngSave,
          persist,
        }),
      });
      if (persist && data.saved_config_path) {
        const msg = `Saved YAML config to ${data.saved_config_path}`;
        setStatus(msg);
        showToast(msg, "success");
      }
    } catch (err) {
      showToast(err.message, "error");
    }
  }

  [els.optLosslessComp, els.optFastLoad, els.optJpegPreview, els.optHdrMode].forEach((el) => {
    el.addEventListener("change", () => syncDngSaveOptions(false));
  });

  els.optExposure.addEventListener("input", () => {
    const ev = Math.max(-5, Math.min(5, Math.round(Number(els.optExposure.value || 0) * 20) / 20));
    app.dngSave.exposure = ev;
    els.exposureReadout.textContent = formatEv(ev);
    if (app.exposureRafId === null) {
      app.exposureRafId = requestAnimationFrame(() => {
        app.exposureRafId = null;
        redraw();
      });
    }
  });
  els.optExposure.addEventListener("change", () => syncDngSaveOptions(false));
  els.btnResetExposure.addEventListener("click", () => {
    els.optExposure.value = 0;
    app.dngSave.exposure = 0;
    els.exposureReadout.textContent = "+0.00 EV";
    redraw();
    syncDngSaveOptions(false);
    setStatus("Exposure reset to 0.00 EV");
  });

  els.btnSaveYaml.addEventListener("click", () => syncDngSaveOptions(true));

  els.btnZoomIn.addEventListener("click", () => zoomBy(1.25));
  els.btnZoomOut.addEventListener("click", () => zoomBy(1 / 1.25));
  els.btnZoomFit.addEventListener("click", () => fitToWindow(true));
  els.btnZoom100.addEventListener("click", zoomTo100);
  els.btnRefresh.addEventListener("click", () => refreshState(false));
  els.fileFilter.addEventListener("input", renderFileList);

  els.btnPrev.addEventListener("click", () => stepFile(-1));
  els.btnNext.addEventListener("click", () => stepFile(1));
  els.btnFull.addEventListener("click", () => {
    if (app.fullWidth > 0) {
      setCropRect({ x: 0, y: 0, width: app.fullWidth, height: app.fullHeight }, true);
    }
  });
  els.btnClear.addEventListener("click", clearCropWithViewRestore);
  els.btnSave.addEventListener("click", () => saveCurrentCrop(false));
  els.btnSaveNext.addEventListener("click", () => saveCurrentCrop(true));

  [els.coordX, els.coordY, els.coordW, els.coordH].forEach((inp) => {
    inp.addEventListener("change", () => {
      if (app.fullWidth <= 0) return;
      const x = parseInt(els.coordX.value, 10) || 0;
      const y = parseInt(els.coordY.value, 10) || 0;
      const w = parseInt(els.coordW.value, 10) || 0;
      const h = parseInt(els.coordH.value, 10) || 0;
      if (w <= 0 || h <= 0) {
        setCropRect(null, true);
      } else {
        setCropRect({ x, y, width: w, height: h }, true);
      }
    });
  });

  function toggleHelpModal(force = null) {
    const show = force === null ? els.helpModal.classList.contains("hidden") : force;
    els.helpModal.classList.toggle("hidden", !show);
  }

  els.btnHelp.addEventListener("click", () => toggleHelpModal(true));
  els.helpModalClose.addEventListener("click", () => toggleHelpModal(false));
  els.helpModal.addEventListener("click", (e) => {
    if (e.target === els.helpModal) toggleHelpModal(false);
  });
  els.dirModal.addEventListener("click", (e) => {
    if (e.target === els.dirModal) closeDirModal();
  });

  // Keyboard shortcuts
  function isInputFocused() {
    const el = document.activeElement;
    return (
      el &&
      (el.tagName === "INPUT" || el.tagName === "TEXTAREA" || el.tagName === "SELECT")
    );
  }

  window.addEventListener("keydown", (e) => {
    if (!els.dirModal.classList.contains("hidden")) {
      if (e.key === "Escape") closeDirModal();
      return;
    }
    if (!els.helpModal.classList.contains("hidden")) {
      if (e.key === "Escape" || e.key === "?" || e.key === "F1") {
        e.preventDefault();
        toggleHelpModal(false);
      }
      return;
    }

    if (e.key === "F1") {
      e.preventDefault();
      toggleHelpModal();
      return;
    }
    if (e.key === "F5") {
      e.preventDefault();
      refreshState(false);
      return;
    }

    if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "s") {
      e.preventDefault();
      saveCurrentCrop(e.altKey);
      return;
    }
    if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "o") {
      e.preventDefault();
      openDirModal(e.shiftKey ? "output" : "work");
      return;
    }
    if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "z" && !isInputFocused()) {
      e.preventDefault();
      undoCrop();
      return;
    }

    if (isInputFocused()) {
      if (e.key === "Escape") document.activeElement.blur();
      return;
    }

    if (e.key === " ") {
      e.preventDefault();
      app.spaceHeld = true;
      if (!app.dragMode) els.canvas.style.cursor = "grab";
      return;
    }

    if (e.key === "Enter") {
      e.preventDefault();
      saveCurrentCrop(false);
      return;
    }
    if (e.key === "Escape" || e.key === "Delete" || e.key.toLowerCase() === "c") {
      e.preventDefault();
      clearCropWithViewRestore();
      return;
    }
    if (e.key.toLowerCase() === "a") {
      e.preventDefault();
      if (app.fullWidth > 0) {
        setCropRect({ x: 0, y: 0, width: app.fullWidth, height: app.fullHeight }, true);
      }
      return;
    }
    if (e.key === "[" || e.key === "PageUp") {
      e.preventDefault();
      stepFile(-1);
      return;
    }
    if (e.key === "]" || e.key === "PageDown") {
      e.preventDefault();
      stepFile(1);
      return;
    }
    if (e.key === "+" || e.key === "=") {
      e.preventDefault();
      zoomBy(1.25);
      return;
    }
    if (e.key === "-" || e.key === "_") {
      e.preventDefault();
      zoomBy(1 / 1.25);
      return;
    }
    if (e.key === "0" || e.key.toLowerCase() === "f") {
      e.preventDefault();
      fitToWindow(true);
      return;
    }
    if (e.key === "1") {
      e.preventDefault();
      zoomTo100();
      return;
    }
    if (e.key.toLowerCase() === "m") {
      e.preventDefault();
      setMode(app.mode === "physical" ? "metadata" : "physical");
      return;
    }
    if (e.key.toLowerCase() === "r") {
      e.preventDefault();
      refreshState(false);
      return;
    }
    if (e.key === "?") {
      e.preventDefault();
      toggleHelpModal();
      return;
    }

    // Arrow key nudging / resizing / navigation
    const arrowMap = {
      ArrowLeft: [-1, 0],
      ArrowRight: [1, 0],
      ArrowUp: [0, -1],
      ArrowDown: [0, 1],
    };
    if (arrowMap[e.key]) {
      e.preventDefault();
      const [dx, dy] = arrowMap[e.key];
      const step = e.shiftKey ? 10 : 1;
      if (!app.cropRect && !e.ctrlKey) {
        if (dx < 0) stepFile(-1);
        else if (dx > 0) stepFile(1);
      } else {
        nudgeCrop(dx * step, dy * step, e.ctrlKey);
      }
    }
  });

  window.addEventListener("keyup", (e) => {
    if (e.key === " ") {
      app.spaceHeld = false;
      if (!app.dragMode) els.canvas.style.cursor = "crosshair";
    }
  });

  window.addEventListener("resize", resizeCanvas);

  async function refreshState(selectFirst = false) {
    try {
      app.infoCache.clear();
      const params = new URLSearchParams(window.location.search);
      const q = params.has("remote") ? `?remote=${encodeURIComponent(params.get("remote"))}` : "";
      const data = await apiJson(`/api/state${q}`);
      applyStatePayload(data, selectFirst);
    } catch (err) {
      showToast(`Failed to load workspace state: ${err.message}`, "error");
    }
  }

  resizeCanvas();
  refreshState(true);
})();
