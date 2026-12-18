"""Export trained Random Forest (120 trees), 6-band cube, and 3 sample GeoTIFF patches for portable FastAPI inference."""

import json
import time
from pathlib import Path

import joblib
import numpy as np
from osgeo import gdal
from scipy.ndimage import uniform_filter

gdal.UseExceptions()

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT / "data"
OUT_DIR = ROOT / "outputs"
SAMPLES_DIR = OUT_DIR / "sample_patches"
SAMPLES_DIR.mkdir(parents=True, exist_ok=True)


def compute_13_features(bands6: np.ndarray) -> np.ndarray:
    """Compute the exact 13 features from a (6, H, W) float32 array matching train_eval.py."""
    blue, green, red, nir, swir16, swir22 = [bands6[i].astype(np.float32) for i in range(6)]
    eps = 1e-6
    ndwi = ((green - nir) / (green + nir + eps)).astype(np.float32)
    mndwi = ((green - swir16) / (green + swir16 + eps)).astype(np.float32)
    ndvi = ((nir - red) / (nir + red + eps)).astype(np.float32)
    ndbi = ((swir16 - nir) / (swir16 + nir + eps)).astype(np.float32)

    ndwi_mean3 = uniform_filter(ndwi, size=3, mode="nearest").astype(np.float32)
    mndwi_mean3 = uniform_filter(mndwi, size=3, mode="nearest").astype(np.float32)
    nir_mean3 = uniform_filter(nir, size=3, mode="nearest").astype(np.float32)

    return np.stack(
        [blue, green, red, nir, swir16, swir22, ndwi, mndwi, ndvi, ndbi, ndwi_mean3, mndwi_mean3, nir_mean3],
        axis=-1,
    )


def pack_rf_numpy(rf_model) -> dict[str, np.ndarray]:
    """Flatten sklearn RandomForestClassifier trees into contiguous NumPy arrays."""
    cl_list, cr_list, feat_list, thr_list, prob_list, roots = [], [], [], [], [], []
    offset = 0
    max_depth = 0
    for est in rf_model.estimators_:
        t = est.tree_
        n_nodes = t.node_count
        roots.append(offset)
        max_depth = max(max_depth, int(t.max_depth))

        cl = t.children_left.astype(np.int32).copy()
        cr = t.children_right.astype(np.int32).copy()
        cl = np.where(cl >= 0, cl + offset, -1)
        cr = np.where(cr >= 0, cr + offset, -1)

        feat = t.feature.astype(np.int16).copy()
        thr = t.threshold.astype(np.float64).copy()
        val = t.value[:, 0, :].astype(np.float64)
        denom = np.maximum(val.sum(axis=1), 1e-12)
        prob = (val[:, 1] / denom).astype(np.float32)

        cl_list.append(cl)
        cr_list.append(cr)
        feat_list.append(feat)
        thr_list.append(thr)
        prob_list.append(prob)
        offset += n_nodes

    return {
        "children_left": np.concatenate(cl_list),
        "children_right": np.concatenate(cr_list),
        "feature": np.concatenate(feat_list),
        "threshold": np.concatenate(thr_list),
        "prob_water": np.concatenate(prob_list),
        "tree_roots": np.array(roots, dtype=np.int32),
        "max_depth": np.array([max_depth], dtype=np.int32),
    }


def predict_portable(flat_rf: dict[str, np.ndarray], X: np.ndarray) -> np.ndarray:
    """Fast L2-cache-friendly per-tree prediction with active pixel compaction."""
    n_samples = X.shape[0]
    cl = flat_rf["children_left"]
    cr = flat_rf["children_right"]
    feat = flat_rf["feature"]
    thr = flat_rf["threshold"]
    prob = flat_rf["prob_water"]
    roots = flat_rf["tree_roots"]
    max_depth = int(flat_rf["max_depth"][0])
    n_trees = len(roots)
    X64 = np.ascontiguousarray(X, dtype=np.float64)

    acc = np.zeros(n_samples, dtype=np.float64)
    all_px = np.arange(n_samples, dtype=np.int32)

    for r in roots:
        node = np.full(n_samples, int(r), dtype=np.int32)
        px = all_px
        for _ in range(max_depth):
            f = feat[node]
            m = f >= 0
            if not np.any(m):
                break
            px = px[m]
            nd = node[m]
            vals = X64[px, f[m]]
            nxt = np.where(vals <= thr[nd], cl[nd], cr[nd])
            node = nxt
            # Store current node back into an array? Even cleaner: write leaf probs when leaf!
            leaf = feat[nxt] < 0
            if np.any(leaf):
                acc[px[leaf]] += prob[nxt[leaf]]
            keep = ~leaf
            if not np.any(keep):
                break
            px = px[keep]
            node = nxt[keep]

    return (acc / float(n_trees)).astype(np.float32)


def save_6band_geotiff(path: Path, patch6: np.ndarray, gt: tuple, proj: str) -> None:
    _, rows, cols = patch6.shape
    drv = gdal.GetDriverByName("GTiff")
    ds = drv.Create(str(path), cols, rows, 6, gdal.GDT_Float32, options=["COMPRESS=NONE", "INTERLEAVE=BAND"])
    ds.SetGeoTransform(gt)
    ds.SetProjection(proj)
    names = ["B02_blue", "B03_green", "B04_red", "B08_nir", "B11_swir16", "B12_swir22"]
    for i in range(6):
        b = ds.GetRasterBand(i + 1)
        b.SetDescription(names[i])
        b.WriteArray(patch6[i].astype(np.float32))
    ds.FlushCache()
    ds = None


def main() -> None:
    rf = joblib.load(OUT_DIR / "model_rf.joblib")
    flat_rf = pack_rf_numpy(rf)
    npz_rf_path = OUT_DIR / "model_rf_numpy.npz"
    np.savez_compressed(npz_rf_path, **flat_rf)
    print(f"Saved {npz_rf_path.name}: trees={len(flat_rf['tree_roots'])}, nodes={len(flat_rf['feature'])}, size={npz_rf_path.stat().st_size/1024:.1f} KB")

    ds = gdal.Open(str(DATA_DIR / "s2_bands.tif"))
    gt = ds.GetGeoTransform()
    proj = ds.GetProjection()
    cols, rows = ds.RasterXSize, ds.RasterYSize
    bands_f32 = np.stack([ds.GetRasterBand(i).ReadAsArray() for i in range(1, 7)], axis=0).astype(np.float32)
    ds = None

    scl_ds = gdal.Open(str(DATA_DIR / "s2_scl.tif"))
    scl = scl_ds.GetRasterBand(1).ReadAsArray()
    scl_ds = None

    valid = (~np.isin(scl, [0, 1, 3, 8, 9, 10])) & np.all(np.isfinite(bands_f32) & (bands_f32 >= 0.0), axis=0)
    bands_clean_f32 = np.where(valid[None, :, :], bands_f32, 0.0).astype(np.float32)
    bands_f16 = bands_clean_f32.astype(np.float16)

    cube_path = OUT_DIR / "s2_bands_6ch.npz"
    np.savez_compressed(cube_path, bands=bands_f16, valid=valid.astype(np.uint8))
    print(f"Saved {cube_path.name}: shape={bands_f16.shape}, range=[{bands_clean_f32.min():.4f}, {bands_clean_f32.max():.4f}], size={cube_path.stat().st_size/(1024*1024):.2f} MB")

    # Equivalence test: 256x256 patch in Zone_4 (y=150..406, x=960..1216) using f16 input
    t0 = time.perf_counter()
    feats_f32 = compute_13_features(bands_clean_f32[:, 150:406, 960:1216]).reshape(-1, 13)
    feats_f16 = compute_13_features(bands_f16[:, 150:406, 960:1216].astype(np.float32)).reshape(-1, 13)
    t_feat = (time.perf_counter() - t0) * 1000

    p_sklearn = rf.predict_proba(feats_f32)[:, 1]
    t1 = time.perf_counter()
    p_portable_f32 = predict_portable(flat_rf, feats_f32)
    t_inf = (time.perf_counter() - t1) * 1000
    p_portable_f16 = predict_portable(flat_rf, feats_f16)

    diff_f32 = float(np.max(np.abs(p_sklearn - p_portable_f32)))
    diff_f16 = float(np.mean(np.abs(p_sklearn - p_portable_f16)))
    match_f32 = float(np.mean((p_sklearn >= 0.5) == (p_portable_f32 >= 0.5)) * 100.0)
    match_f16 = float(np.mean((p_sklearn >= 0.5) == (p_portable_f16 >= 0.5)) * 100.0)
    print(f"EQUIV_F32: max_diff={diff_f32:.8f}, class_match={match_f32:.4f}%")
    print(f"EQUIV_F16: mean_abs_diff={diff_f16:.6f}, class_match={match_f16:.4f}%, feat_ms={t_feat:.1f}, inf_ms={t_inf:.1f}")
    assert diff_f32 < 1e-5, f"Tree mismatch: {diff_f32}"

    # Export 3 uncompressed 256x256 sample 6-band GeoTIFF patches
    patches = [
        ("zone4_promzona_256x256.tif", 960, 150),
        ("zone2_grebnoy_256x256.tif", 820, 960),
        ("zone3_severny_256x256.tif", 300, 160),
    ]
    x0, px, rx, y0, ry, py = gt
    for fname, x_col, y_row in patches:
        sub = bands_clean_f32[:, y_row : y_row + 256, x_col : x_col + 256]
        sub_gt = (x0 + x_col * px, px, rx, y0 + y_row * py, ry, py)
        p_out = SAMPLES_DIR / fname
        save_6band_geotiff(p_out, sub, sub_gt, proj)
        print(f"Saved sample patch {fname}: {p_out.stat().st_size/(1024*1024):.2f} MB")


if __name__ == "__main__":
    main()
