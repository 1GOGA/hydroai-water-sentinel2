(function (global) {
  "use strict";

  var SCENE_W = 1376;
  var SCENE_H = 1348;
  var cropX = 960;
  var cropY = 150;
  var cropSize = 256;
  var activeMode = "sample";
  var lastSampleId = "krasnodar";
  var lastUploadedFile = null;
  var isLiveFastApi = false;
  var presetsMeta = null;
  var presetCache = {};

  var root = document.documentElement;
  var themeBtn = document.getElementById("themeToggleBtn");
  var pill = document.getElementById("runtimeModePill");
  var cropMapWrap = document.getElementById("cropMapWrap");
  var cropMapImg = document.getElementById("cropMapImg");
  var cropBox = document.getElementById("cropBox");
  var cropSizeBtns = document.getElementById("cropSizeBtns");
  var resetRostovBtn = document.getElementById("resetRostovBtn");
  var cropCoordsLbl = document.getElementById("cropCoordsLbl");
  var rfThrSlider = document.getElementById("rfThrSlider");
  var rfThrLbl = document.getElementById("rfThrLbl");
  var cleanSmallCheck = document.getElementById("cleanSmallCheck");
  var swirGuardCheck = document.getElementById("swirGuardCheck");
  var runBtn = document.getElementById("runBtn");
  var dropZone = document.getElementById("dropZone");
  var uploadInput = document.getElementById("uploadInput");
  var uploadFileName = document.getElementById("uploadFileName");
  var inferStatus = document.getElementById("inferStatus");
  var downloadMaskBtn = document.getElementById("downloadMaskBtn");
  var inferRgbImg = document.getElementById("inferRgbImg");
  var inferNdwiImg = document.getElementById("inferNdwiImg");
  var inferRfImg = document.getElementById("inferRfImg");
  var inferMetrics = document.getElementById("inferMetrics");
  var inferNote = document.getElementById("inferNote");
  var zoomModal = document.getElementById("zoomModal");
  var zoomTitle = document.getElementById("zoomTitle");
  var zoomImg = document.getElementById("zoomImg");
  var zoomCap = document.getElementById("zoomCap");
  var closeZoomBtn = document.getElementById("closeZoomBtn");

  function esc(str) {
    return String(str)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function applyTheme(dark) {
    if (dark) {
      root.setAttribute("data-theme", "dark");
    } else {
      root.removeAttribute("data-theme");
    }
    if (themeBtn) {
      themeBtn.setAttribute("aria-pressed", dark ? "true" : "false");
      themeBtn.textContent = dark ? "Светлая тема" : "Тёмная тема";
    }
    try { localStorage.setItem("water_dzz_theme", dark ? "dark" : "light"); } catch (e) {}
  }

  (function initTheme() {
    var saved = null;
    try { saved = localStorage.getItem("water_dzz_theme"); } catch (e) {}
    applyTheme(saved === "dark");
    if (themeBtn) {
      themeBtn.addEventListener("click", function () {
        applyTheme(root.getAttribute("data-theme") !== "dark");
      });
    }
  })();

  function clearAllPressed() {
    document.querySelectorAll("#citySampleBtns .chip-btn, #cropPresetBtns .chip-btn").forEach(function (b) {
      b.setAttribute("aria-pressed", "false");
    });
  }

  function clampCrop(nx, ny, sz) {
    cropSize = sz;
    cropX = Math.max(0, Math.min(Math.round(nx), SCENE_W - cropSize));
    cropY = Math.max(0, Math.min(Math.round(ny), SCENE_H - cropSize));
    if (cropBox) {
      cropBox.style.left = (cropX / SCENE_W * 100).toFixed(2) + "%";
      cropBox.style.top = (cropY / SCENE_H * 100).toFixed(2) + "%";
      cropBox.style.width = (cropSize / SCENE_W * 100).toFixed(2) + "%";
      cropBox.style.height = (cropSize / SCENE_H * 100).toFixed(2) + "%";
    }
    if (cropCoordsLbl && activeMode === "rostov") {
      var km = (cropSize * 10 / 1000).toFixed(2);
      cropCoordsLbl.textContent = "Ростов: X=" + cropX + ", Y=" + cropY + " · " + cropSize + "×" + cropSize + " пкс (" + km + "×" + km + " км)";
    }
  }

  function setExternalPreview(rgbB64, caption) {
    if (cropMapImg && rgbB64) cropMapImg.src = rgbB64;
    if (cropBox) cropBox.hidden = true;
    if (cropSizeBtns) cropSizeBtns.hidden = true;
    if (resetRostovBtn) resetRostovBtn.hidden = !isLiveFastApi;
    if (cropMapWrap) cropMapWrap.style.cursor = "default";
    if (cropCoordsLbl) cropCoordsLbl.textContent = caption;
  }

  function setRostovPreview() {
    activeMode = "rostov";
    lastSampleId = null;
    lastUploadedFile = null;
    if (cropMapImg) cropMapImg.src = "assets/rostov_overview.jpg";
    if (cropBox) cropBox.hidden = false;
    if (cropSizeBtns) cropSizeBtns.hidden = false;
    if (resetRostovBtn) resetRostovBtn.hidden = true;
    if (cropMapWrap) cropMapWrap.style.cursor = "crosshair";
    clampCrop(cropX, cropY, cropSize);
  }

  function renderMetrics(d) {
    if (!inferMetrics) return;
    var hasRef = d.ref_area_ha !== null && d.ref_area_ha !== undefined;
    var thirdTile = hasRef
      ? { l: "Эталон WorldCover", v: d.ref_area_ha.toFixed(2) + " га", cls: "is-cyan" }
      : (d.clean_small
          ? {
              l: "Шум до очистки (NDWI / RF)",
              v: d.ndwi_removed_blobs + " / " + d.rf_removed_blobs + " пят.",
              cls: (d.rf_removed_blobs < d.ndwi_removed_blobs ? "is-teal" : "")
            }
          : { l: "Эталон WorldCover", v: "н/д", cls: "is-cyan" });
    var fourthVal = (d.rf_iou !== null && d.rf_iou !== undefined)
      ? (d.rf_iou.toFixed(3) + " vs " + d.ndwi_iou.toFixed(3))
      : (d.rf_water_pct + "% воды");
    var items = [
      { l: "Площадь NDWI > 0", v: d.ndwi_area_ha.toFixed(2) + " га", cls: "is-orange" },
      { l: "Площадь Random Forest", v: d.rf_area_ha.toFixed(2) + " га", cls: "is-teal" },
      thirdTile,
      { l: (d.rf_iou !== null && d.rf_iou !== undefined) ? "IoU RF vs NDWI" : "Доля воды RF", v: fourthVal, cls: "" },
      { l: "Время расчёта", v: d.inference_ms + " мс", cls: "" }
    ];
    inferMetrics.innerHTML = items.map(function (it) {
      return (
        '<div class="metric-tile">' +
          '<div class="metric-l">' + esc(it.l) + '</div>' +
          '<div class="metric-v ' + it.cls + '">' + esc(it.v) + '</div>' +
        '</div>'
      );
    }).join("");
  }

  function applyResult(d) {
    if (!d) return;
    if (d.rgb_b64 && inferRgbImg) inferRgbImg.src = d.rgb_b64;
    if (d.ndwi_b64 && inferNdwiImg) inferNdwiImg.src = d.ndwi_b64;
    if (d.rf_b64 && inferRfImg) inferRfImg.src = d.rf_b64;

    if (downloadMaskBtn && d.rf_b64) {
      downloadMaskBtn.href = d.rf_b64;
      var safeName = (d.location_title || d.filename || "rostov_crop").replace(/[^a-zA-Z0-9_\u0400-\u04FF-]+/g, "_");
      downloadMaskBtn.download = "water_mask_" + safeName + ".png";
      downloadMaskBtn.hidden = false;
    }

    if ((d.location_title || d.filename) && d.rgb_b64) {
      var title = d.location_title || d.filename;
      setExternalPreview(d.rgb_b64, title + " · " + d.width + "×" + d.height + " пкс");
    }

    renderMetrics(d);

    if (inferStatus) {
      var locName = d.location_title || d.filename;
      var prefix = locName ? (locName + " · ") : "";
      inferStatus.textContent = d.mode === "sentinel2_6band_rf"
        ? (prefix + "Random Forest · " + d.trees + " дер. · " + d.inference_ms + " мс")
        : ("RGB-превью (" + d.width + "×" + d.height + ") · " + d.inference_ms + " мс");
    }

    if (inferNote) {
      if (d.warning) {
        inferNote.textContent = d.warning;
      } else if (d.location_title) {
        var locNoise = d.clean_small
          ? (" · Шумовых пятен до ГИС-очистки: NDWI — " + d.ndwi_removed_blobs + ", RF — " + d.rf_removed_blobs + ".")
          : ".";
        inferNote.textContent = d.location_title + ": " + (d.location_subtitle || "") + " (сцена " + (d.scene_id || "") + ", " + (d.date || "") + ")" + locNoise;
      } else {
        var cleanMsg = d.clean_small
          ? (" · Шумовых пятен до очистки: NDWI — " + d.ndwi_removed_blobs + ", RF — " + d.rf_removed_blobs)
          : "";
        inferNote.textContent = "Кадр " + d.width + "×" + d.height + " пкс пересчитан по 6 каналам Sentinel-2" + cleanMsg + ".";
      }
    }
  }

  /* ---- Client-Side Static Interactive Demo Engine (GitHub Pages mode) ---- */
  function loadImagePixels(url) {
    return new Promise(function (resolve, reject) {
      var img = new Image();
      img.onload = function () {
        var c = document.createElement("canvas");
        c.width = img.naturalWidth;
        c.height = img.naturalHeight;
        var ctx = c.getContext("2d");
        ctx.drawImage(img, 0, 0);
        resolve({
          width: c.width,
          height: c.height,
          data: ctx.getImageData(0, 0, c.width, c.height).data
        });
      };
      img.onerror = function () { reject(new Error("Не удалось загрузить " + url)); };
      img.src = url;
    });
  }

  function encodePngDataUrl(rgbaArr, w, h) {
    var c = document.createElement("canvas");
    c.width = w;
    c.height = h;
    var ctx = c.getContext("2d");
    var idata = new ImageData(rgbaArr, w, h);
    ctx.putImageData(idata, 0, 0);
    return c.toDataURL("image/png");
  }

  function cleanSmallComponents8(mask, w, h, minPixels) {
    var n = w * h;
    var out = new Uint8Array(mask);
    var visited = new Uint8Array(n);
    var queue = new Int32Array(n);
    var comp = new Int32Array(n);
    var removedBlobs = 0;
    var dxs = [-1, 0, 1, -1, 1, -1, 0, 1];
    var dys = [-1, -1, -1, 0, 0, 1, 1, 1];

    for (var i = 0; i < n; i++) {
      if (out[i] === 0 || visited[i]) continue;
      var qh = 0, qt = 0, clen = 0;
      queue[qt++] = i;
      visited[i] = 1;
      while (qh < qt) {
        var cur = queue[qh++];
        comp[clen++] = cur;
        var cx = cur % w;
        var cy = (cur / w) | 0;
        for (var k = 0; k < 8; k++) {
          var nx = cx + dxs[k];
          var ny = cy + dys[k];
          if (nx < 0 || nx >= w || ny < 0 || ny >= h) continue;
          var ni = ny * w + nx;
          if (out[ni] && !visited[ni]) {
            visited[ni] = 1;
            queue[qt++] = ni;
          }
        }
      }
      if (clen < minPixels) {
        removedBlobs++;
        for (var j = 0; j < clen; j++) out[comp[j]] = 0;
      }
    }
    return { mask: out, removed: removedBlobs };
  }

  function renderOverlayDataUrl(rgbBytes, mask, w, h, colorRgb) {
    var n = w * h;
    var out = new Uint8ClampedArray(n * 4);
    var rCol = colorRgb ? colorRgb[0] : 0;
    var gCol = colorRgb ? colorRgb[1] : 0;
    var bCol = colorRgb ? colorRgb[2] : 0;
    var alpha = 0.88;
    var oneMinusA = 1.0 - alpha;

    for (var i = 0; i < n; i++) {
      var idx = i * 4;
      if (!mask) {
        out[idx] = rgbBytes[idx];
        out[idx + 1] = rgbBytes[idx + 1];
        out[idx + 2] = rgbBytes[idx + 2];
      } else {
        var br = rgbBytes[idx] * 0.56;
        var bg = rgbBytes[idx + 1] * 0.56;
        var bb = rgbBytes[idx + 2] * 0.56;
        if (mask[i]) {
          out[idx] = Math.round(br * oneMinusA + rCol * alpha);
          out[idx + 1] = Math.round(bg * oneMinusA + gCol * alpha);
          out[idx + 2] = Math.round(bb * oneMinusA + bCol * alpha);
        } else {
          out[idx] = Math.round(br);
          out[idx + 1] = Math.round(bg);
          out[idx + 2] = Math.round(bb);
        }
      }
      out[idx + 3] = 255;
    }
    return encodePngDataUrl(out, w, h);
  }

  function calcIoU(refMask, predMask, n) {
    var inter = 0, uni = 0, refSum = 0;
    for (var i = 0; i < n; i++) {
      var r = refMask[i];
      var p = predMask[i];
      if (r) refSum++;
      if (r || p) uni++;
      if (r && p) inter++;
    }
    if (uni === 0) return refSum === 0 ? 1.0 : 0.0;
    return Math.round((inter / uni) * 10000) / 10000;
  }

  function ensurePresetsMeta() {
    if (presetsMeta) return Promise.resolve(presetsMeta);
    return fetch("demo_presets/presets.json").then(function (r) {
      if (!r.ok) throw new Error("Не найден demo_presets/presets.json");
      return r.json();
    }).then(function (arr) {
      presetsMeta = {};
      arr.forEach(function (it) { presetsMeta[it.id] = it; });
      return presetsMeta;
    });
  }

  function loadPresetTensors(presetId) {
    if (presetCache[presetId]) return Promise.resolve(presetCache[presetId]);
    return ensurePresetsMeta().then(function (metaMap) {
      var meta = metaMap[presetId];
      if (!meta) throw new Error("Неизвестный пресет: " + presetId);
      return Promise.all([
        loadImagePixels("demo_presets/" + presetId + "_rgb.png"),
        loadImagePixels("demo_presets/" + presetId + "_prob.png"),
        loadImagePixels("demo_presets/" + presetId + "_meta.png")
      ]).then(function (imgs) {
        var pack = { meta: meta, rgb: imgs[0], prob: imgs[1], metaImg: imgs[2] };
        presetCache[presetId] = pack;
        return pack;
      });
    });
  }

  function runStaticPreset(presetId) {
    activeMode = "sample";
    lastSampleId = presetId;
    lastUploadedFile = null;
    if (runBtn) runBtn.disabled = true;
    if (inferStatus) inferStatus.textContent = "Пересчёт по карте вероятностей...";

    loadPresetTensors(presetId).then(function (pack) {
      var t0 = performance.now();
      var meta = pack.meta;
      var w = meta.width, h = meta.height, n = w * h;
      var rfThr = rfThrSlider ? parseFloat(rfThrSlider.value) : 0.75;
      var cleanSmall = cleanSmallCheck ? cleanSmallCheck.checked : true;
      var swirGuard = swirGuardCheck ? swirGuardCheck.checked : true;

      var ndwiMask = new Uint8Array(n);
      var rfMask = new Uint8Array(n);
      var refMask = meta.has_ref ? new Uint8Array(n) : null;
      var probData = pack.prob.data;
      var metaData = pack.metaImg.data;

      for (var i = 0; i < n; i++) {
        var idx = i * 4;
        if (metaData[idx] > 127) ndwiMask[i] = 1;
        var pVal = probData[idx];
        var passRf = (pVal / 255.0) >= (rfThr - 1e-6);
        if (swirGuard && metaData[idx + 1] > 127) passRf = false;
        if (passRf) rfMask[i] = 1;
        if (refMask && metaData[idx + 2] > 127) refMask[i] = 1;
      }

      var ndwiRemoved = 0, rfRemoved = 0;
      if (cleanSmall) {
        var cNdwi = cleanSmallComponents8(ndwiMask, w, h, 20);
        ndwiMask = cNdwi.mask;
        ndwiRemoved = cNdwi.removed;
        var cRf = cleanSmallComponents8(rfMask, w, h, 20);
        rfMask = cRf.mask;
        rfRemoved = cRf.removed;
      }

      var ndwiPx = 0, rfPx = 0, refPx = 0;
      for (var j = 0; j < n; j++) {
        if (ndwiMask[j]) ndwiPx++;
        if (rfMask[j]) rfPx++;
        if (refMask && refMask[j]) refPx++;
      }

      var rgbB64 = renderOverlayDataUrl(pack.rgb.data, null, w, h, null);
      var ndwiB64 = renderOverlayDataUrl(pack.rgb.data, ndwiMask, w, h, [251, 146, 60]);
      var rfB64 = renderOverlayDataUrl(pack.rgb.data, rfMask, w, h, [45, 212, 191]);
      var elapsed = Math.round((performance.now() - t0) * 10) / 10;

      applyResult({
        mode: "sentinel2_6band_rf",
        location_title: meta.title,
        location_subtitle: meta.subtitle,
        scene_id: meta.scene_id,
        date: meta.date,
        crs: meta.crs,
        width: w,
        height: h,
        trees: meta.trees,
        inference_ms: elapsed,
        clean_small: cleanSmall,
        ndwi_removed_blobs: ndwiRemoved,
        rf_removed_blobs: rfRemoved,
        ndwi_area_ha: Math.round(ndwiPx * 0.01 * 100) / 100,
        rf_area_ha: Math.round(rfPx * 0.01 * 100) / 100,
        ref_area_ha: refMask ? (Math.round(refPx * 0.01 * 100) / 100) : null,
        rf_water_pct: Math.round((rfPx / n) * 10000) / 100,
        ndwi_iou: refMask ? calcIoU(refMask, ndwiMask, n) : null,
        rf_iou: refMask ? calcIoU(refMask, rfMask, n) : null,
        rgb_b64: rgbB64,
        ndwi_b64: ndwiB64,
        rf_b64: rfB64
      });
    }).catch(function (err) {
      if (inferStatus) inferStatus.textContent = "Ошибка демо";
      if (inferNote) inferNote.textContent = err.message;
    }).finally(function () {
      if (runBtn) runBtn.disabled = false;
    });
  }

  function runStaticImagePreview(fileObj) {
    var fname = (fileObj.name || "").toLowerCase();
    if (fname.endsWith(".tif") || fname.endsWith(".tiff") || fname.endsWith(".npz")) {
      if (inferStatus) inferStatus.textContent = "Нужен локальный FastAPI для .tif";
      if (inferNote) {
        inferNote.textContent = "На статическом GitHub Pages загруженные 6-канальные GeoTIFF не считаются — используйте готовые пресеты выше или запустите FastAPI/Docker локально.";
      }
      return;
    }

    var reader = new FileReader();
    reader.onload = function () {
      var img = new Image();
      img.onload = function () {
        var t0 = performance.now();
        var maxSide = 512;
        var scale = Math.min(1, maxSide / Math.max(img.naturalWidth, img.naturalHeight));
        var w = Math.max(1, Math.round(img.naturalWidth * scale));
        var h = Math.max(1, Math.round(img.naturalHeight * scale));
        var c = document.createElement("canvas");
        c.width = w; c.height = h;
        var ctx = c.getContext("2d");
        ctx.drawImage(img, 0, 0, w, h);
        var pxData = ctx.getImageData(0, 0, w, h).data;
        var n = w * h;
        var proxyMask = new Uint8Array(n);
        var cnt = 0;
        for (var i = 0; i < n; i++) {
          var r = pxData[i * 4] / 255.0;
          var g = pxData[i * 4 + 1] / 255.0;
          var b = pxData[i * 4 + 2] / 255.0;
          var ndwiProxy = (g - r) / (g + r + 1e-4);
          if (ndwiProxy > 0.02 && r < 0.35 && b >= r) {
            proxyMask[i] = 1;
            cnt++;
          }
        }
        applyResult({
          mode: "rgb_preview",
          filename: fileObj.name,
          width: w,
          height: h,
          trees: 0,
          inference_ms: Math.round((performance.now() - t0) * 10) / 10,
          clean_small: false,
          ndwi_removed_blobs: 0,
          rf_removed_blobs: 0,
          warning: "Загружен обычный RGB-снимок (3 канала без NIR и SWIR). Для полноценного Random Forest нужен 6-канальный GeoTIFF Sentinel-2 через FastAPI.",
          ndwi_area_ha: Math.round(cnt * 0.01 * 100) / 100,
          rf_area_ha: Math.round(cnt * 0.01 * 100) / 100,
          ref_area_ha: null,
          rf_water_pct: Math.round((cnt / n) * 10000) / 100,
          ndwi_iou: null,
          rf_iou: null,
          rgb_b64: renderOverlayDataUrl(pxData, null, w, h, null),
          ndwi_b64: renderOverlayDataUrl(pxData, proxyMask, w, h, [251, 146, 60]),
          rf_b64: renderOverlayDataUrl(pxData, proxyMask, w, h, [56, 189, 248])
        });
      };
      img.src = reader.result;
    };
    reader.readAsDataURL(fileObj);
  }

  /* ---- FastAPI Live Server Calls ---- */
  function runSampleCity(sampleId) {
    if (!isLiveFastApi) {
      runStaticPreset(sampleId);
      return;
    }
    activeMode = "sample";
    lastSampleId = sampleId;
    lastUploadedFile = null;
    if (runBtn) runBtn.disabled = true;
    if (inferStatus) inferStatus.textContent = "Считаю 6 каналов локации...";
    fetch("predict/sample/" + encodeURIComponent(sampleId), {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        ndwi_thr: 0.0,
        rf_thr: rfThrSlider ? parseFloat(rfThrSlider.value) : 0.75,
        clean_small: cleanSmallCheck ? cleanSmallCheck.checked : true,
        swir_guard: swirGuardCheck ? swirGuardCheck.checked : true
      })
    }).then(function (r) {
      if (!r.ok) return r.text().then(function (t) { throw new Error(t || ("HTTP " + r.status)); });
      return r.json();
    }).then(applyResult).catch(function (err) {
      if (inferStatus) inferStatus.textContent = "Ошибка расчёта";
      if (inferNote) inferNote.textContent = err.message;
    }).finally(function () {
      if (runBtn) runBtn.disabled = false;
    });
  }

  function runRostovCrop() {
    if (!isLiveFastApi) return;
    activeMode = "rostov";
    if (runBtn) runBtn.disabled = true;
    if (inferStatus) inferStatus.textContent = "Считаю квадрат Ростова...";
    fetch("predict/crop", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        x: cropX,
        y: cropY,
        size: cropSize,
        ndwi_thr: 0.0,
        rf_thr: rfThrSlider ? parseFloat(rfThrSlider.value) : 0.75,
        clean_small: cleanSmallCheck ? cleanSmallCheck.checked : true,
        swir_guard: swirGuardCheck ? swirGuardCheck.checked : true
      })
    }).then(function (r) {
      if (!r.ok) return r.text().then(function (t) { throw new Error(t || ("HTTP " + r.status)); });
      return r.json();
    }).then(applyResult).catch(function (err) {
      if (inferStatus) inferStatus.textContent = "Ошибка расчёта";
      if (inferNote) inferNote.textContent = err.message;
    }).finally(function () {
      if (runBtn) runBtn.disabled = false;
    });
  }

  function runUploadFile(fileObj) {
    var f = fileObj || (uploadInput && uploadInput.files && uploadInput.files[0]);
    if (!f) return;
    activeMode = "upload";
    lastUploadedFile = f;
    lastSampleId = null;
    clearAllPressed();
    if (uploadFileName) uploadFileName.textContent = "Файл: " + f.name;
    if (!isLiveFastApi) {
      runStaticImagePreview(f);
      return;
    }

    var fd = new FormData();
    fd.append("file", f);
    fd.append("ndwi_thr", "0.0");
    fd.append("rf_thr", rfThrSlider ? String(rfThrSlider.value) : "0.75");
    fd.append("clean_small", (cleanSmallCheck && cleanSmallCheck.checked) ? "true" : "false");
    fd.append("swir_guard", (swirGuardCheck && swirGuardCheck.checked) ? "true" : "false");

    if (runBtn) runBtn.disabled = true;
    if (inferStatus) inferStatus.textContent = "Обработка загруженного файла...";
    fetch("predict/upload", { method: "POST", body: fd }).then(function (r) {
      if (!r.ok) return r.text().then(function (t) { throw new Error(t || ("HTTP " + r.status)); });
      return r.json();
    }).then(applyResult).catch(function (err) {
      if (inferStatus) inferStatus.textContent = "Ошибка загрузки";
      if (inferNote) inferNote.textContent = err.message;
    }).finally(function () {
      if (runBtn) runBtn.disabled = false;
    });
  }

  function rerunCurrent() {
    if (activeMode === "sample" && lastSampleId) {
      runSampleCity(lastSampleId);
    } else if (activeMode === "upload" && lastUploadedFile) {
      runUploadFile(lastUploadedFile);
    } else if (isLiveFastApi) {
      runRostovCrop();
    } else {
      runStaticPreset(lastSampleId || "krasnodar");
    }
  }

  document.querySelectorAll("#citySampleBtns .chip-btn").forEach(function (btn) {
    btn.addEventListener("click", function () {
      clearAllPressed();
      btn.setAttribute("aria-pressed", "true");
      runSampleCity(btn.getAttribute("data-sample"));
    });
  });

  document.querySelectorAll("#cropPresetBtns .chip-btn").forEach(function (btn) {
    btn.addEventListener("click", function () {
      clearAllPressed();
      btn.setAttribute("aria-pressed", "true");
      if (isLiveFastApi) {
        setRostovPreview();
        clampCrop(parseInt(btn.getAttribute("data-cx"), 10), parseInt(btn.getAttribute("data-cy"), 10), cropSize);
        runRostovCrop();
      } else {
        runStaticPreset(btn.getAttribute("data-preset"));
      }
    });
  });

  if (resetRostovBtn) {
    resetRostovBtn.addEventListener("click", function () {
      if (!isLiveFastApi) return;
      clearAllPressed();
      var firstRostov = document.querySelector("#cropPresetBtns .chip-btn");
      if (firstRostov) firstRostov.setAttribute("aria-pressed", "true");
      setRostovPreview();
      if (firstRostov) {
        clampCrop(parseInt(firstRostov.getAttribute("data-cx"), 10), parseInt(firstRostov.getAttribute("data-cy"), 10), cropSize);
      }
      runRostovCrop();
    });
  }

  document.querySelectorAll("#cropSizeBtns .chip-btn").forEach(function (btn) {
    btn.addEventListener("click", function () {
      document.querySelectorAll("#cropSizeBtns .chip-btn").forEach(function (b) { b.setAttribute("aria-pressed", "false"); });
      btn.setAttribute("aria-pressed", "true");
      clampCrop(cropX, cropY, parseInt(btn.getAttribute("data-csize"), 10));
    });
  });

  if (cropMapWrap) {
    cropMapWrap.addEventListener("click", function (ev) {
      if (!isLiveFastApi || activeMode !== "rostov") return;
      var rect = cropMapWrap.getBoundingClientRect();
      var px = (ev.clientX - rect.left) / rect.width * SCENE_W;
      var py = (ev.clientY - rect.top) / rect.height * SCENE_H;
      clearAllPressed();
      clampCrop(px - cropSize / 2, py - cropSize / 2, cropSize);
    });
  }

  if (rfThrSlider && rfThrLbl) {
    rfThrSlider.addEventListener("input", function () {
      rfThrLbl.textContent = parseFloat(rfThrSlider.value).toFixed(2);
    });
    rfThrSlider.addEventListener("change", rerunCurrent);
  }
  if (cleanSmallCheck) cleanSmallCheck.addEventListener("change", rerunCurrent);
  if (swirGuardCheck) swirGuardCheck.addEventListener("change", rerunCurrent);
  if (runBtn) runBtn.addEventListener("click", rerunCurrent);

  if (uploadInput) {
    uploadInput.addEventListener("change", function () {
      var f = uploadInput.files && uploadInput.files[0];
      if (f) runUploadFile(f);
    });
  }

  if (dropZone) {
    ["dragenter", "dragover"].forEach(function (evName) {
      dropZone.addEventListener(evName, function (ev) {
        ev.preventDefault();
        dropZone.classList.add("is-dragover");
      });
    });
    ["dragleave", "drop"].forEach(function (evName) {
      dropZone.addEventListener(evName, function (ev) {
        ev.preventDefault();
        dropZone.classList.remove("is-dragover");
      });
    });
    dropZone.addEventListener("drop", function (ev) {
      var files = ev.dataTransfer && ev.dataTransfer.files;
      if (files && files.length) runUploadFile(files[0]);
    });
  }

  document.querySelectorAll(".zoomable").forEach(function (img) {
    img.addEventListener("click", function () {
      if (!zoomModal) return;
      zoomImg.src = img.src;
      zoomTitle.textContent = img.getAttribute("data-zoom-title") || "Просмотр";
      zoomCap.textContent = img.getAttribute("data-caption") || "";
      if (typeof zoomModal.showModal === "function") zoomModal.showModal();
    });
  });

  if (closeZoomBtn && zoomModal) {
    closeZoomBtn.addEventListener("click", function () { zoomModal.close(); });
    zoomModal.addEventListener("click", function (ev) {
      if (ev.target === zoomModal) zoomModal.close();
    });
  }

  function startStaticMode() {
    isLiveFastApi = false;
    if (pill) {
      pill.textContent = "Interactive Demo";
      pill.classList.add("is-demo");
    }
    runStaticPreset("krasnodar");
  }

  var isGithubPages = /github\.io$/i.test(global.location.hostname || "");
  if (isGithubPages || (global.location.protocol !== "http:" && global.location.protocol !== "https:")) {
    startStaticMode();
  } else {
    fetch("health").then(function (r) {
      if (!r.ok) throw new Error("No FastAPI");
      return r.json();
    }).then(function (data) {
      if (data && data.status === "ready" && data.live_inference) {
        isLiveFastApi = true;
        if (pill) {
          pill.textContent = "FastAPI Live";
          pill.classList.add("is-live");
        }
        runSampleCity("krasnodar");
      } else {
        startStaticMode();
      }
    }).catch(startStaticMode);
  }
})(window);
