import json
from pathlib import Path

import geopandas as gpd
import joblib
import numpy as np
from osgeo import gdal
from scipy.ndimage import uniform_filter
from shapely.geometry import box
from sklearn.ensemble import RandomForestClassifier

gdal.UseExceptions()

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT / "data"
OUT_DIR = ROOT / "outputs"
OUT_DIR.mkdir(parents=True, exist_ok=True)

FEATURE_NAMES = [
    "blue",
    "green",
    "red",
    "nir",
    "swir16",
    "swir22",
    "NDWI",
    "MNDWI",
    "NDVI",
    "NDBI",
    "NDWI_mean3",
    "MNDWI_mean3",
    "NIR_mean3",
]


def save_raster(path: Path, arr: np.ndarray, gt: tuple, proj: str, dtype: int, nodata: float, desc: str) -> None:
    rows, cols = arr.shape
    driver = gdal.GetDriverByName("GTiff")
    ds = driver.Create(str(path), cols, rows, 1, dtype, options=["COMPRESS=DEFLATE", "TILED=YES"])
    ds.SetGeoTransform(gt)
    ds.SetProjection(proj)
    band = ds.GetRasterBand(1)
    band.SetDescription(desc)
    band.SetNoDataValue(nodata)
    band.WriteArray(arr)
    ds.FlushCache()
    ds = None


def compute_metrics(y_true: np.ndarray, y_pred: np.ndarray) -> dict:
    yt = y_true.astype(bool)
    yp = y_pred.astype(bool)
    tp = int(np.sum(yt & yp))
    fp = int(np.sum(~yt & yp))
    fn = int(np.sum(yt & ~yp))
    tn = int(np.sum(~yt & ~yp))
    iou = tp / (tp + fp + fn) if (tp + fp + fn) > 0 else 0.0
    precision = tp / (tp + fp) if (tp + fp) > 0 else 0.0
    recall = tp / (tp + fn) if (tp + fn) > 0 else 0.0
    f1 = (2 * precision * recall) / (precision + recall) if (precision + recall) > 0 else 0.0
    return {
        "iou": round(iou, 6),
        "f1": round(f1, 6),
        "precision": round(precision, 6),
        "recall": round(recall, 6),
        "tp": tp,
        "fp": fp,
        "fn": fn,
        "tn": tn,
        "ref_water_px": int(tp + fn),
        "pred_water_px": int(tp + fp),
    }


def main() -> None:
    cfg = json.loads((ROOT / "config.json").read_text(encoding="utf-8"))
    seed = int(cfg["random_seed"])
    crs = cfg["crs"]
    ndwi_thr0 = float(cfg["ndwi_baseline_threshold"])

    bands_ds = gdal.Open(str(DATA_DIR / "s2_bands.tif"))
    gt = bands_ds.GetGeoTransform()
    proj = bands_ds.GetProjection()
    cols = bands_ds.RasterXSize
    rows = bands_ds.RasterYSize
    bands = np.stack([bands_ds.GetRasterBand(i).ReadAsArray() for i in range(1, 7)], axis=0).astype(np.float32)
    bands_ds = None

    scl_ds = gdal.Open(str(DATA_DIR / "s2_scl.tif"))
    scl = scl_ds.GetRasterBand(1).ReadAsArray()
    scl_ds = None

    ref_ds = gdal.Open(str(DATA_DIR / "ref_water.tif"))
    ref_water = ref_ds.GetRasterBand(1).ReadAsArray()
    ref_ds = None

    # Spatial 2x2 quadrant split aligned to pixel boundaries
    mid_row = rows // 2
    mid_col = cols // 2
    x0, px, _, y0, _, py = gt
    xmin = x0
    xmid = x0 + mid_col * px
    xmax = x0 + cols * px
    ymax = y0
    ymid = y0 + mid_row * py
    ymin = y0 + rows * py

    zone_defs = [
        {"zone_id": 1, "zone_name": "Zone_1_SW_Don", "label_ru": "ЮЗ: река Дон (запад)", "split": "train", "geom": box(xmin, ymin, xmid, ymid), "row_slice": slice(mid_row, rows), "col_slice": slice(0, mid_col)},
        {"zone_id": 2, "zone_name": "Zone_2_SE_Grebnoy_Zeleny", "label_ru": "ЮВ: Гребной канал и Зелёный о-в", "split": "control_test", "geom": box(xmid, ymin, xmax, ymid), "row_slice": slice(mid_row, rows), "col_slice": slice(mid_col, cols)},
        {"zone_id": 3, "zone_name": "Zone_3_NW_Severny", "label_ru": "СЗ: Северное вдхр. и Темерник", "split": "train", "geom": box(xmin, ymid, xmid, ymax), "row_slice": slice(0, mid_row), "col_slice": slice(0, mid_col)},
        {"zone_id": 4, "zone_name": "Zone_4_NE_Rostovskoe_More", "label_ru": "СВ: Ростовское море", "split": "control_test", "geom": box(xmid, ymid, xmax, ymax), "row_slice": slice(0, mid_row), "col_slice": slice(mid_col, cols)},
    ]

    zones_gdf = gpd.GeoDataFrame(
        [{k: v for k, v in z.items() if k not in ("geom", "row_slice", "col_slice")} for z in zone_defs],
        geometry=[z["geom"] for z in zone_defs],
        crs=crs,
    )
    zones_gdf.to_file(DATA_DIR / "zones.gpkg", driver="GPKG")
    zones_gdf.to_file(DATA_DIR / "zones.geojson", driver="GeoJSON")

    zone_masks = {}
    train_mask = np.zeros((rows, cols), dtype=bool)
    test_mask = np.zeros((rows, cols), dtype=bool)
    for z in zone_defs:
        zm = np.zeros((rows, cols), dtype=bool)
        zm[z["row_slice"], z["col_slice"]] = True
        zone_masks[z["zone_name"]] = zm
        w_cnt = int(ref_water[zm].sum())
        print(f"{z['zone_name']} ({z['split']}): ref_water = {w_cnt} px ({w_cnt * 100 / 10000:.2f} ha)")
        if w_cnt <= 500:
            raise RuntimeError(f"Zone {z['zone_name']} has too few water pixels: {w_cnt}")
        if z["split"] == "train":
            train_mask |= zm
        else:
            test_mask |= zm

    valid = (~np.isin(scl, [0, 1, 3, 8, 9, 10])) & np.all(np.isfinite(bands) & (bands >= 0.0), axis=0)
    blue, green, red, nir, swir16, swir22 = [np.where(valid, bands[i], 0.0).astype(np.float32) for i in range(6)]

    eps = 1e-6
    ndwi = ((green - nir) / (green + nir + eps)).astype(np.float32)
    mndwi = ((green - swir16) / (green + swir16 + eps)).astype(np.float32)
    ndvi = ((nir - red) / (nir + red + eps)).astype(np.float32)
    ndbi = ((swir16 - nir) / (swir16 + nir + eps)).astype(np.float32)

    ndwi_mean3 = uniform_filter(ndwi, size=3, mode="nearest").astype(np.float32)
    mndwi_mean3 = uniform_filter(mndwi, size=3, mode="nearest").astype(np.float32)
    nir_mean3 = uniform_filter(nir, size=3, mode="nearest").astype(np.float32)

    features = np.stack(
        [blue, green, red, nir, swir16, swir22, ndwi, mndwi, ndvi, ndbi, ndwi_mean3, mndwi_mean3, nir_mean3],
        axis=-1,
    )

    # Baseline 1: NDWI > 0.0
    mask_ndwi_zero = ((ndwi > ndwi_thr0) & valid).astype(np.uint8)

    # Baseline 2: Tuned NDWI threshold on train zones
    train_valid = valid & train_mask
    y_train_all = ref_water[train_valid]
    ndwi_train_all = ndwi[train_valid]
    best_thr = 0.0
    best_f1 = -1.0
    for thr in np.round(np.arange(-0.20, 0.301, 0.02), 2):
        m = compute_metrics(y_train_all, ndwi_train_all > thr)
        if m["f1"] > best_f1:
            best_f1 = m["f1"]
            best_thr = float(thr)
    print(f"\nBest NDWI threshold on train: {best_thr:.2f} (train F1={best_f1:.4f})")
    mask_ndwi_tuned = ((ndwi > best_thr) & valid).astype(np.uint8)

    # Stratified sampling for RandomForest on train zones
    rng = np.random.default_rng(seed)
    pos_idx = np.flatnonzero(train_valid & (ref_water == 1))
    neg_idx = np.flatnonzero(train_valid & (ref_water == 0))
    n_pos = min(len(pos_idx), 30000)
    n_neg = min(len(neg_idx), 60000)
    sel_pos = rng.choice(pos_idx, size=n_pos, replace=False)
    sel_neg = rng.choice(neg_idx, size=n_neg, replace=False)
    sel_idx = np.concatenate([sel_pos, sel_neg])
    rng.shuffle(sel_idx)

    flat_features = features.reshape(-1, len(FEATURE_NAMES))
    flat_ref = ref_water.reshape(-1)
    X_train = flat_features[sel_idx]
    y_train = flat_ref[sel_idx]

    print(f"Training RandomForest on {len(y_train)} samples (pos={n_pos}, neg={n_neg})...")
    rf = RandomForestClassifier(
        n_estimators=120,
        max_depth=16,
        min_samples_leaf=5,
        n_jobs=-1,
        random_state=seed,
    )
    rf.fit(X_train, y_train)
    joblib.dump(rf, OUT_DIR / "model_rf.joblib", compress=3)

    # Predict probabilities in chunks to keep memory usage predictable
    flat_valid = valid.reshape(-1)
    valid_indices = np.flatnonzero(flat_valid)
    prob_flat = np.zeros(rows * cols, dtype=np.float32)
    chunk_size = 250000
    for start in range(0, len(valid_indices), chunk_size):
        chunk_idx = valid_indices[start : start + chunk_size]
        prob_flat[chunk_idx] = rf.predict_proba(flat_features[chunk_idx])[:, 1].astype(np.float32)

    prob_ml = prob_flat.reshape(rows, cols)
    mask_ml = ((prob_ml >= 0.5) & valid).astype(np.uint8)

    save_raster(OUT_DIR / "ndwi.tif", np.where(valid, ndwi, -9999.0).astype(np.float32), gt, proj, gdal.GDT_Float32, -9999.0, "ndwi")
    save_raster(OUT_DIR / "mask_ndwi.tif", mask_ndwi_zero, gt, proj, gdal.GDT_Byte, 255, "mask_ndwi_zero")
    save_raster(OUT_DIR / "mask_ml.tif", mask_ml, gt, proj, gdal.GDT_Byte, 255, "mask_ml")
    save_raster(OUT_DIR / "prob_ml.tif", np.where(valid, prob_ml, -1.0).astype(np.float32), gt, proj, gdal.GDT_Float32, -1.0, "prob_ml")

    def eval_region(region_mask: np.ndarray) -> dict:
        m = region_mask & valid
        yt = ref_water[m]
        return {
            "pixels": int(m.sum()),
            "ndwi_zero": compute_metrics(yt, mask_ndwi_zero[m]),
            "ndwi_tuned": compute_metrics(yt, mask_ndwi_tuned[m]),
            "rf_model": compute_metrics(yt, mask_ml[m]),
        }

    metrics = {
        "scene_id": cfg["scene_id"],
        "ndwi_baseline_threshold": ndwi_thr0,
        "ndwi_tuned_threshold": best_thr,
        "train_samples": {"total": int(len(y_train)), "water": int(n_pos), "non_water": int(n_neg)},
        "feature_importances": {
            name: round(float(imp), 6)
            for name, imp in sorted(zip(FEATURE_NAMES, rf.feature_importances_), key=lambda x: -x[1])
        },
        "splits": {
            "control_test": eval_region(test_mask),
            "train": eval_region(train_mask),
            "full_scene": eval_region(np.ones((rows, cols), dtype=bool)),
        },
        "control_zones": {
            z["zone_name"]: eval_region(zone_masks[z["zone_name"]])
            for z in zone_defs
            if z["split"] == "control_test"
        },
        "all_zones": {
            z["zone_name"]: eval_region(zone_masks[z["zone_name"]])
            for z in zone_defs
        },
    }

    (OUT_DIR / "metrics.json").write_text(json.dumps(metrics, ensure_ascii=False, indent=2), encoding="utf-8")

    print("\n=== Control Test Results (Zone_2 + Zone_4) ===")
    for model_key in ("ndwi_zero", "ndwi_tuned", "rf_model"):
        r = metrics["splits"]["control_test"][model_key]
        print(f"  {model_key:11s}: IoU={r['iou']:.4f}, F1={r['f1']:.4f}, P={r['precision']:.4f}, R={r['recall']:.4f} (TP={r['tp']}, FP={r['fp']}, FN={r['fn']})")

    for zname, zres in metrics["control_zones"].items():
        print(f"\n  Zone: {zname}")
        for model_key in ("ndwi_zero", "ndwi_tuned", "rf_model"):
            r = zres[model_key]
            print(f"    {model_key:11s}: IoU={r['iou']:.4f}, F1={r['f1']:.4f}, P={r['precision']:.4f}, R={r['recall']:.4f}")


if __name__ == "__main__":
    main()
