import base64
import csv
import io
import json
import struct
import time
import zlib
from pathlib import Path

import numpy as np
from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse, HTMLResponse
from fastapi.staticfiles import StaticFiles
from PIL import Image
from pydantic import BaseModel, Field
from scipy.ndimage import label, uniform_filter

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT / "data"
OUT_DIR = ROOT / "outputs"
APP_DIR = ROOT / "docs"
SAMPLES_DIR = APP_DIR / "samples"

app = FastAPI(
    title="HydroAI Sentinel-2 Water Segmentation",
    description="Random Forest (120 trees) + SWIR & GIS pipeline for open water detection on Sentinel-2 L2A",
    version="2.3.0",
)

NO_CACHE_HEADERS = {
    "Cache-Control": "no-store, no-cache, must-revalidate, max-age=0",
    "Pragma": "no-cache",
    "Expires": "0",
}

if (APP_DIR / "assets").exists():
    app.mount("/assets", StaticFiles(directory=APP_DIR / "assets"), name="app-assets")
if (APP_DIR / "demo_presets").exists():
    app.mount("/demo_presets", StaticFiles(directory=APP_DIR / "demo_presets"), name="app-demo-presets")

_ENGINE: dict | None = None


class CropRequest(BaseModel):
    x: int = Field(960, ge=0, le=1376)
    y: int = Field(150, ge=0, le=1348)
    size: int = Field(256, ge=128, le=512)
    ndwi_thr: float = Field(0.0, ge=-0.3, le=0.5)
    rf_thr: float = Field(0.75, ge=0.1, le=0.95)
    clean_small: bool = True
    swir_guard: bool = True


class SampleRequest(BaseModel):
    ndwi_thr: float = Field(0.0, ge=-0.3, le=0.5)
    rf_thr: float = Field(0.75, ge=0.1, le=0.95)
    clean_small: bool = True
    swir_guard: bool = True


def _load_json(path: Path) -> dict:
    if not path.exists():
        raise HTTPException(status_code=404, detail=f"Artifact not found: {path.name}")
    return json.loads(path.read_text(encoding="utf-8"))


def _load_areas() -> list[dict]:
    csv_path = OUT_DIR / "areas_by_zone.csv"
    if not csv_path.exists():
        raise HTTPException(status_code=404, detail="areas_by_zone.csv not found")
    with csv_path.open(encoding="utf-8") as f:
        return list(csv.DictReader(f))


def load_inference_engine() -> dict:
    global _ENGINE
    if _ENGINE is not None:
        return _ENGINE

    rf_npz = OUT_DIR / "model_rf_numpy.npz"
    cube_npz = OUT_DIR / "s2_bands_6ch.npz"
    if not rf_npz.exists() or not cube_npz.exists():
        raise HTTPException(
            status_code=503,
            detail="Portable inference assets not exported yet (run src/export_portable_inference.py).",
        )

    rf_data = np.load(rf_npz)
    rf_dict = {k: rf_data[k] for k in rf_data.files}

    cube_data = np.load(cube_npz)
    bands_f16 = cube_data["bands"]
    valid = cube_data["valid"].astype(bool)

    rgb_path = APP_DIR / "assets" / "rostov_overview.jpg"
    rgb_arr = None
    if rgb_path.exists():
        rgb_arr = np.array(
            Image.open(rgb_path).convert("RGB").resize((bands_f16.shape[2], bands_f16.shape[1]), Image.Resampling.BILINEAR),
            dtype=np.uint8,
        )

    ref_path = DATA_DIR / "ref_water.tif"
    ref_arr = (np.array(Image.open(ref_path)) > 0) if ref_path.exists() else None

    _ENGINE = {
        "rf": rf_dict,
        "bands_f16": bands_f16,
        "valid": valid,
        "rgb": rgb_arr,
        "ref": ref_arr,
    }
    return _ENGINE


def _predict_rf_probs(rf: dict[str, np.ndarray], X: np.ndarray) -> np.ndarray:
    n_samples = X.shape[0]
    cl = rf["children_left"]
    cr = rf["children_right"]
    feat = rf["feature"]
    thr = rf["threshold"]
    prob = rf["prob_water"]
    roots = rf["tree_roots"]
    n_trees = len(roots)
    X64_T = np.ascontiguousarray(X.T, dtype=np.float64)

    acc = np.zeros(n_samples, dtype=np.float64)
    all_px = np.arange(n_samples, dtype=np.int32)

    for r in roots:
        px = all_px
        node = np.full(n_samples, int(r), dtype=np.int32)
        while True:
            f = feat[node]
            m = f >= 0
            if not np.any(m):
                acc[px] += prob[node]
                break
            if not np.all(m):
                acc[px[~m]] += prob[node[~m]]
                px = px[m]
                node = node[m]
                f = f[m]
            vals = X64_T[f, px]
            node = np.where(vals <= thr[node], cl[node], cr[node])

    return (acc / float(n_trees)).astype(np.float32)


def _clean_small_components(mask: np.ndarray, min_pixels: int = 20) -> tuple[np.ndarray, int]:
    labeled, n_comp = label(mask, structure=np.ones((3, 3), dtype=np.int8))
    if n_comp == 0:
        return mask, 0
    counts = np.bincount(labeled.ravel())
    keep = counts >= min_pixels
    keep[0] = False
    removed = int(np.sum(counts[1:] < min_pixels))
    return keep[labeled], removed


def _encode_overlay_b64(rgb_u8: np.ndarray, mask: np.ndarray | None, color_rgb: tuple[int, int, int] | None) -> str:
    if mask is None or color_rgb is None:
        arr = rgb_u8
    else:
        base = rgb_u8.astype(np.float32) * 0.56
        col = np.array(color_rgb, dtype=np.float32)
        alpha = 0.88
        out = np.where(mask[..., None], base * (1.0 - alpha) + col * alpha, base)
        arr = np.clip(np.round(out), 0, 255).astype(np.uint8)

    buf = io.BytesIO()
    Image.fromarray(arr, mode="RGB").save(buf, format="PNG", optimize=True)
    return "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode("ascii")


def _compute_features_from_bands6(bands6: np.ndarray, valid: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    b_clean = np.where(valid[None, :, :], bands6.astype(np.float32), 0.0)
    blue, green, red, nir, swir16, swir22 = [b_clean[i] for i in range(6)]
    eps = 1e-6
    ndwi = ((green - nir) / (green + nir + eps)).astype(np.float32)
    mndwi = ((green - swir16) / (green + swir16 + eps)).astype(np.float32)
    ndvi = ((nir - red) / (nir + red + eps)).astype(np.float32)
    ndbi = ((swir16 - nir) / (swir16 + nir + eps)).astype(np.float32)

    ndwi_mean3 = uniform_filter(ndwi, size=3, mode="nearest").astype(np.float32)
    mndwi_mean3 = uniform_filter(mndwi, size=3, mode="nearest").astype(np.float32)
    nir_mean3 = uniform_filter(nir, size=3, mode="nearest").astype(np.float32)

    feats = np.stack(
        [blue, green, red, nir, swir16, swir22, ndwi, mndwi, ndvi, ndbi, ndwi_mean3, mndwi_mean3, nir_mean3],
        axis=-1,
    )
    return feats, ndwi


def _calc_iou(ref: np.ndarray | None, pred: np.ndarray) -> float | None:
    if ref is None:
        return None
    union = int(np.sum(ref | pred))
    if union == 0:
        return 1.0 if int(np.sum(ref)) == 0 else 0.0
    return round(int(np.sum(ref & pred)) / union, 4)


def _read_multiband_tif(raw: bytes) -> np.ndarray:
    if len(raw) < 8:
        raise ValueError("Файл слишком мал для TIFF")
    endian = raw[:2]
    if endian == b"II":
        bo = "<"
    elif endian == b"MM":
        bo = ">"
    else:
        raise ValueError("Неверная сигнатура TIFF")
    magic = struct.unpack(bo + "H", raw[2:4])[0]
    if magic != 42:
        raise ValueError("Поддерживается только стандартный TIFF (не BigTIFF)")
    ifd_off = struct.unpack(bo + "I", raw[4:8])[0]
    num_entries = struct.unpack(bo + "H", raw[ifd_off : ifd_off + 2])[0]

    type_sizes = {1: 1, 2: 1, 3: 2, 4: 4, 5: 8, 6: 1, 8: 2, 9: 4, 11: 4, 12: 8}
    type_codes = {1: "B", 3: "H", 4: "I", 6: "b", 8: "h", 9: "i", 11: "f", 12: "d"}

    tags: dict[int, list] = {}
    pos = ifd_off + 2
    for _ in range(num_entries):
        tag, dtype, count = struct.unpack(bo + "HHI", raw[pos : pos + 8])
        val_bytes = raw[pos + 8 : pos + 12]
        sz = type_sizes.get(dtype, 1) * count
        data_bytes = val_bytes if sz <= 4 else raw[struct.unpack(bo + "I", val_bytes)[0] : struct.unpack(bo + "I", val_bytes)[0] + sz]
        code = type_codes.get(dtype)
        if code:
            tags[tag] = list(struct.unpack(bo + f"{count}{code}", data_bytes[:sz]))
        pos += 12

    width = int(tags[256][0])
    height = int(tags[257][0])
    samples = int(tags.get(277, [1])[0])
    bps = int(tags.get(258, [8])[0])
    comp = int(tags.get(259, [1])[0])
    planar = int(tags.get(284, [1])[0])
    sample_fmt = int(tags.get(339, [1])[0])
    offsets = tags[273]
    counts = tags[279]

    if comp not in (1, 8):
        raise ValueError(f"Сжатие TIFF #{comp} не поддерживается (нужен несжатый или DEFLATE GeoTIFF)")
    if width > 1024 or height > 1024:
        raise ValueError("Максимальный размер загружаемого кадра — 1024×1024 пикселей")

    np_dt = {
        (32, 3): np.dtype(bo + "f4"),
        (16, 1): np.dtype(bo + "u2"),
        (8, 1): np.dtype(bo + "u1"),
    }.get((bps, sample_fmt))
    if np_dt is None:
        raise ValueError(f"Неподдерживаемый формат пикселей TIFF (bps={bps}, fmt={sample_fmt})")

    chunks = []
    for off, cnt in zip(offsets, counts):
        part = raw[off : off + cnt]
        if comp == 8:
            part = zlib.decompress(part)
        chunks.append(part)
    buf = b"".join(chunks)

    arr = np.frombuffer(buf, dtype=np_dt)
    if planar == 2:
        arr = arr.reshape((samples, height, width))
    else:
        arr = arr.reshape((height, width, samples)).transpose(2, 0, 1)

    arr_f32 = arr.astype(np.float32)
    if sample_fmt == 1 and float(np.max(arr_f32)) > 2.0:
        arr_f32 /= 10000.0
    return arr_f32


def _bands_to_rgb_u8(bands6: np.ndarray) -> np.ndarray:
    rgb = np.stack([bands6[2], bands6[1], bands6[0]], axis=-1)
    vis = np.clip(rgb / 0.25, 0.0, 1.0) ** 0.72
    return np.clip(np.round(vis * 255.0), 0, 255).astype(np.uint8)


def _run_rf_inference(
    bands6: np.ndarray,
    valid: np.ndarray,
    rgb_u8: np.ndarray,
    ref_mask: np.ndarray | None,
    ndwi_thr: float,
    rf_thr: float,
    clean_small: bool,
    rf_dict: dict[str, np.ndarray],
    swir_guard: bool = True,
) -> dict:
    t0 = time.perf_counter()
    h, w = bands6.shape[1], bands6.shape[2]
    feats, ndwi = _compute_features_from_bands6(bands6, valid)
    flat_x = feats.reshape(-1, 13)
    probs = _predict_rf_probs(rf_dict, flat_x).reshape(h, w)

    ndwi_mask = (ndwi > ndwi_thr) & valid
    rf_mask = (probs >= rf_thr) & valid
    if swir_guard:
        mndwi = feats[:, :, 7]
        swir_dry = ((bands6[4] > 0.15) | (bands6[5] > 0.12)) & (mndwi < -0.10)
        rf_mask = rf_mask & (~swir_dry)

    ndwi_removed = 0
    rf_removed = 0
    if clean_small:
        ndwi_mask, ndwi_removed = _clean_small_components(ndwi_mask, 20)
        rf_mask, rf_removed = _clean_small_components(rf_mask, 20)

    elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 1)
    px_ha = 0.01
    ndwi_px = int(np.sum(ndwi_mask))
    rf_px = int(np.sum(rf_mask))
    ref_px = int(np.sum(ref_mask)) if ref_mask is not None else None

    return {
        "mode": "sentinel2_6band_rf",
        "width": w,
        "height": h,
        "trees": int(len(rf_dict["tree_roots"])),
        "features": 13,
        "inference_ms": elapsed_ms,
        "rf_thr": rf_thr,
        "swir_guard": swir_guard,
        "clean_small": clean_small,
        "ndwi_removed_blobs": ndwi_removed,
        "rf_removed_blobs": rf_removed,
        "ndwi_px": ndwi_px,
        "rf_px": rf_px,
        "ref_px": ref_px,
        "ndwi_area_ha": round(ndwi_px * px_ha, 2),
        "rf_area_ha": round(rf_px * px_ha, 2),
        "ref_area_ha": round(ref_px * px_ha, 2) if ref_px is not None else None,
        "rf_water_pct": round((rf_px / float(h * w)) * 100.0, 2),
        "ndwi_iou": _calc_iou(ref_mask, ndwi_mask),
        "rf_iou": _calc_iou(ref_mask, rf_mask),
        "rgb_b64": _encode_overlay_b64(rgb_u8, None, None),
        "ndwi_b64": _encode_overlay_b64(rgb_u8, ndwi_mask, (251, 146, 60)),
        "rf_b64": _encode_overlay_b64(rgb_u8, rf_mask, (45, 212, 191)),
    }


@app.get("/health")
def health() -> dict:
    passport = _load_json(OUT_DIR / "passport.json")
    return {
        "status": "ready",
        "project_name": passport.get("project_name"),
        "region_name": passport.get("region_name"),
        "scene_id": passport.get("scene_id"),
        "crs": passport.get("crs"),
        "model_sha256": passport.get("files_sha256", {}).get("outputs/model_rf.joblib"),
        "live_inference": (OUT_DIR / "model_rf_numpy.npz").exists(),
    }


@app.get("/metrics")
def get_metrics() -> dict:
    return _load_json(OUT_DIR / "metrics.json")


@app.get("/areas")
def get_areas() -> dict:
    rows = _load_areas()
    return {"zones": rows, "count": len(rows)}


@app.get("/passport")
def get_passport() -> dict:
    return _load_json(OUT_DIR / "passport.json")


@app.post("/predict/crop")
def predict_crop(req: CropRequest) -> dict:
    eng = load_inference_engine()
    bands_f16 = eng["bands_f16"]
    _, rows, cols = bands_f16.shape
    sz = int(min(req.size, rows, cols))
    x0 = max(0, min(int(req.x), cols - sz))
    y0 = max(0, min(int(req.y), rows - sz))

    sub_bands = bands_f16[:, y0 : y0 + sz, x0 : x0 + sz].astype(np.float32)
    sub_valid = eng["valid"][y0 : y0 + sz, x0 : x0 + sz]
    sub_rgb = _bands_to_rgb_u8(sub_bands)
    sub_ref = eng["ref"][y0 : y0 + sz, x0 : x0 + sz] if eng["ref"] is not None else None

    res = _run_rf_inference(
        sub_bands,
        sub_valid,
        sub_rgb,
        sub_ref,
        req.ndwi_thr,
        req.rf_thr,
        req.clean_small,
        eng["rf"],
        swir_guard=req.swir_guard,
    )
    res["crop"] = {"x": x0, "y": y0, "size": sz}
    return res


@app.get("/samples/list")
def list_samples() -> dict:
    mf = SAMPLES_DIR / "samples_manifest.json"
    if not mf.exists():
        return {"samples": []}
    return {"samples": json.loads(mf.read_text(encoding="utf-8"))}


@app.post("/predict/sample/{sample_id}")
def predict_sample(sample_id: str, req: SampleRequest) -> dict:
    mf = SAMPLES_DIR / "samples_manifest.json"
    if not mf.exists():
        raise HTTPException(status_code=404, detail="samples_manifest.json не найден")
    entries = json.loads(mf.read_text(encoding="utf-8"))
    item = next((e for e in entries if e.get("id") == sample_id), None)
    if item is None:
        raise HTTPException(status_code=404, detail=f"Пример {sample_id} не найден")

    eng = load_inference_engine()
    if "crop" in item and eng.get("ref") is not None:
        c = item["crop"]
        x0, y0, sz = int(c["x"]), int(c["y"]), int(c["size"])
        bands6 = eng["bands_f16"][:, y0 : y0 + sz, x0 : x0 + sz].astype(np.float32)
        valid = eng["valid"][y0 : y0 + sz, x0 : x0 + sz]
        rgb_u8 = _bands_to_rgb_u8(bands6)
        ref_mask = eng["ref"][y0 : y0 + sz, x0 : x0 + sz]
    else:
        tif_path = SAMPLES_DIR / item["filename"]
        if not tif_path.exists():
            raise HTTPException(status_code=404, detail=f"Файл {item['filename']} не найден")
        arr = _read_multiband_tif(tif_path.read_bytes())
        bands6 = arr[:6]
        valid = np.all(np.isfinite(bands6) & (bands6 >= 0.0), axis=0)
        rgb_u8 = _bands_to_rgb_u8(bands6)
        ref_mask = None

    res = _run_rf_inference(
        bands6,
        valid,
        rgb_u8,
        ref_mask,
        req.ndwi_thr,
        req.rf_thr,
        req.clean_small,
        eng["rf"],
        swir_guard=req.swir_guard,
    )
    res["location_title"] = item.get("title")
    res["location_subtitle"] = item.get("subtitle")
    res["scene_id"] = item.get("scene_id")
    res["date"] = item.get("date")
    res["crs"] = item.get("crs")
    res["filename"] = item.get("filename")
    return res


@app.post("/predict/upload")
async def predict_upload(
    file: UploadFile = File(...),
    ndwi_thr: float = Form(0.0),
    rf_thr: float = Form(0.75),
    clean_small: bool = Form(True),
    swir_guard: bool = Form(True),
) -> dict:
    raw = await file.read()
    if len(raw) > 40 * 1024 * 1024:
        raise HTTPException(status_code=413, detail="Файл больше 40 МБ")

    fname = (file.filename or "upload").lower()
    eng = load_inference_engine()

    if fname.endswith((".tif", ".tiff")):
        try:
            arr = _read_multiband_tif(raw)
        except Exception as exc:
            raise HTTPException(status_code=400, detail=f"Ошибка чтения GeoTIFF: {exc}") from exc

        if arr.shape[0] >= 6:
            bands6 = arr[:6]
            valid = np.all(np.isfinite(bands6) & (bands6 >= 0.0), axis=0)
            rgb_u8 = _bands_to_rgb_u8(bands6)
            res = _run_rf_inference(
                bands6,
                valid,
                rgb_u8,
                None,
                ndwi_thr,
                rf_thr,
                clean_small,
                eng["rf"],
                swir_guard=swir_guard,
            )
            res["filename"] = file.filename
            return res

    elif fname.endswith(".npz"):
        try:
            z = np.load(io.BytesIO(raw))
            arr = z["bands"] if "bands" in z else z[z.files[0]]
            if arr.ndim == 3 and arr.shape[0] >= 6:
                bands6 = arr[:6].astype(np.float32)
                valid = np.all(np.isfinite(bands6) & (bands6 >= 0.0), axis=0)
                rgb_u8 = _bands_to_rgb_u8(bands6)
                res = _run_rf_inference(
                    bands6,
                    valid,
                    rgb_u8,
                    None,
                    ndwi_thr,
                    rf_thr,
                    clean_small,
                    eng["rf"],
                    swir_guard=swir_guard,
                )
                res["filename"] = file.filename
                return res
        except Exception as exc:
            raise HTTPException(status_code=400, detail=f"Ошибка чтения NPZ: {exc}") from exc

    try:
        im = Image.open(io.BytesIO(raw)).convert("RGB")
        if max(im.size) > 512:
            im.thumbnail((512, 512), Image.Resampling.BILINEAR)
        rgb_u8 = np.array(im, dtype=np.uint8)
        f = rgb_u8.astype(np.float32) / 255.0
        ndwi_proxy = (f[..., 1] - f[..., 0]) / (f[..., 1] + f[..., 0] + 1e-4)
        mask_proxy = (ndwi_proxy > 0.02) & (f[..., 0] < 0.35) & (f[..., 2] >= f[..., 0])
        h, w = rgb_u8.shape[:2]
        px = int(np.sum(mask_proxy))
        return {
            "mode": "rgb_preview",
            "filename": file.filename,
            "width": w,
            "height": h,
            "trees": 0,
            "features": 3,
            "inference_ms": 12.0,
            "warning": "Загружен обычный RGB-снимок (3 канала без NIR и SWIR). Для полноценного Random Forest нужен 6-канальный GeoTIFF Sentinel-2.",
            "ndwi_px": px,
            "rf_px": px,
            "ndwi_area_ha": round(px * 0.01, 2),
            "rf_area_ha": round(px * 0.01, 2),
            "ref_area_ha": None,
            "rf_water_pct": round((px / float(h * w)) * 100.0, 2),
            "ndwi_iou": None,
            "rf_iou": None,
            "rgb_b64": _encode_overlay_b64(rgb_u8, None, None),
            "ndwi_b64": _encode_overlay_b64(rgb_u8, mask_proxy, (251, 146, 60)),
            "rf_b64": _encode_overlay_b64(rgb_u8, mask_proxy, (56, 189, 248)),
        }
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"Не удалось прочитать файл ({file.filename}): {exc}") from exc


@app.get("/samples/{filename}")
def get_sample_patch(filename: str) -> FileResponse:
    if "/" in filename or "\\" in filename or ".." in filename:
        raise HTTPException(status_code=400, detail="Invalid filename")
    target = SAMPLES_DIR / filename
    if not target.exists() or not target.is_file():
        raise HTTPException(status_code=404, detail=f"Sample not found: {filename}")
    return FileResponse(target, media_type="image/tiff", filename=filename)


@app.get("/lite.css", include_in_schema=False)
def get_lite_styles() -> FileResponse:
    return FileResponse(APP_DIR / "lite.css", media_type="text/css", headers=NO_CACHE_HEADERS)


@app.get("/lite.js", include_in_schema=False)
def get_lite_js() -> FileResponse:
    return FileResponse(APP_DIR / "lite.js", media_type="application/javascript", headers=NO_CACHE_HEADERS)


@app.get("/", response_class=HTMLResponse)
def dashboard() -> FileResponse:
    index_file = APP_DIR / "index.html"
    if not index_file.exists():
        raise HTTPException(status_code=404, detail="docs/index.html not found")
    return FileResponse(index_file, media_type="text/html", headers=NO_CACHE_HEADERS)
