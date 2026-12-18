import csv
import json
from pathlib import Path

import geopandas as gpd
import matplotlib
matplotlib.use("Agg")
import matplotlib.patches as mpatches
import matplotlib.pyplot as plt
import numpy as np
from osgeo import gdal

gdal.UseExceptions()

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT / "data"
OUT_DIR = ROOT / "outputs"
MAPS_DIR = OUT_DIR / "maps"
MAPS_DIR.mkdir(parents=True, exist_ok=True)

plt.rcParams["font.sans-serif"] = ["DejaVu Sans", "Arial", "Liberation Sans"]
plt.rcParams["axes.unicode_minus"] = False


def read_rgb(path: Path) -> tuple[np.ndarray, tuple]:
    ds = gdal.Open(str(path))
    gt = ds.GetGeoTransform()
    r = ds.GetRasterBand(1).ReadAsArray()
    g = ds.GetRasterBand(2).ReadAsArray()
    b = ds.GetRasterBand(3).ReadAsArray()
    ds = None
    rgb = np.stack([r, g, b], axis=-1).astype(np.float32) / 255.0
    rgb = np.clip(rgb, 0.0, 1.0)
    return rgb, gt


def read_single(path: Path) -> np.ndarray:
    ds = gdal.Open(str(path))
    arr = ds.GetRasterBand(1).ReadAsArray()
    ds = None
    return arr


def extent_from_gt(gt: tuple, shape: tuple) -> list[float]:
    rows, cols = shape[:2]
    xmin = gt[0]
    xmax = gt[0] + cols * gt[1]
    ymax = gt[3]
    ymin = gt[3] + rows * gt[5]
    return [xmin, xmax, ymin, ymax]


def overlay_mask(rgb: np.ndarray, mask: np.ndarray, color: tuple[float, float, float], alpha: float = 0.65) -> np.ndarray:
    out = rgb.copy()
    m = mask == 1
    for c in range(3):
        out[..., c] = np.where(m, out[..., c] * (1.0 - alpha) + color[c] * alpha, out[..., c])
    return out


def make_error_image(rgb: np.ndarray, y_true: np.ndarray, y_pred: np.ndarray) -> np.ndarray:
    # Base desaturated dimmed RGB
    gray = np.mean(rgb, axis=-1, keepdims=True)
    base = np.repeat(gray * 0.75 + 0.12, 3, axis=-1)
    yt = y_true == 1
    yp = y_pred == 1
    tp = yt & yp
    fp = (~yt) & yp
    fn = yt & (~yp)

    out = base.copy()
    # TP: bright blue, FP: crimson red, FN: amber/gold
    colors = [
        (tp, (0.08, 0.45, 0.90), 0.78),
        (fp, (0.90, 0.15, 0.15), 0.88),
        (fn, (0.98, 0.70, 0.05), 0.88),
    ]
    for m, col, al in colors:
        for c in range(3):
            out[..., c] = np.where(m, out[..., c] * (1.0 - al) + col[c] * al, out[..., c])
    return np.clip(out, 0.0, 1.0)


def main() -> None:
    rgb, gt = read_rgb(DATA_DIR / "s2_rgb.tif")
    ref = read_single(DATA_DIR / "ref_water.tif")
    mask_ndwi = read_single(OUT_DIR / "mask_ndwi.tif")
    mask_ml = read_single(OUT_DIR / "mask_ml.tif")
    zones = gpd.read_file(DATA_DIR / "zones.gpkg")
    metrics = json.loads((OUT_DIR / "metrics.json").read_text(encoding="utf-8"))
    with (OUT_DIR / "areas_by_zone.csv").open(encoding="utf-8") as f:
        areas = list(csv.DictReader(f))

    rows, cols = ref.shape
    ext = extent_from_gt(gt, ref.shape)

    # 1. Scene + 4 zones
    fig, ax = plt.subplots(figsize=(10, 9), dpi=180)
    ax.imshow(rgb, extent=ext)
    for _, row in zones.iterrows():
        is_train = row["split"] == "train"
        color = "#16a34a" if is_train else "#ef4444"
        ls = "--" if is_train else "-"
        gpd.GeoSeries([row.geometry]).boundary.plot(ax=ax, color=color, linewidth=2.3, linestyle=ls)
        cx, cy = row.geometry.centroid.x, row.geometry.centroid.y
        tag = "TRAIN" if is_train else "CONTROL TEST"
        ax.text(
            cx,
            cy,
            f"{row['label_ru']}\n[{tag}]",
            ha="center",
            va="center",
            fontsize=9.5,
            fontweight="bold",
            color="white",
            bbox=dict(boxstyle="round,pad=0.35", facecolor="#0f172a", edgecolor=color, alpha=0.82, linewidth=1.5),
        )
    ax.set_title("Сцена Sentinel-2 L2A (Ростов-на-Дону, 01.09.2025) и пространственные зоны", fontsize=12, fontweight="bold", pad=18)
    ax.set_xlabel("Восточное смещение, м (EPSG:32637)")
    ax.set_ylabel("Северное смещение, м (EPSG:32637)")
    train_patch = mpatches.Patch(edgecolor="#16a34a", facecolor="none", linestyle="--", linewidth=2, label="Обучающие зоны (Train)")
    test_patch = mpatches.Patch(edgecolor="#ef4444", facecolor="none", linestyle="-", linewidth=2, label="Контрольные зоны (Control Test)")
    ax.legend(handles=[train_patch, test_patch], loc="upper right", framealpha=0.9)
    plt.tight_layout()
    fig.savefig(MAPS_DIR / "01_scene_and_zones.png", dpi=180)
    plt.close(fig)

    # 2. Full scene 2x2 comparison
    fig, axes = plt.subplots(2, 2, figsize=(12, 11), dpi=180)
    panels = [
        ("Исходный снимок Sentinel-2 (RGB)", rgb),
        ("Эталон разметки (ESA WorldCover, класс 80)", overlay_mask(rgb, ref, (0.05, 0.72, 0.85), 0.72)),
        ("Базовый метод: порог NDWI > 0.0", overlay_mask(rgb, mask_ndwi, (0.95, 0.45, 0.05), 0.72)),
        ("ML-модель: Random Forest (13 признаков)", overlay_mask(rgb, mask_ml, (0.10, 0.50, 0.98), 0.72)),
    ]
    for ax, (title, img) in zip(axes.flat, panels):
        ax.imshow(img, extent=ext)
        zones.boundary.plot(ax=ax, color="white", linewidth=0.9, alpha=0.75, linestyle=":")
        ax.set_title(title, fontsize=10.5, fontweight="bold")
        ax.set_xticks([])
        ax.set_yticks([])
    fig.suptitle("Сравнение масок открытой воды по всей сцене (Ростов-на-Дону)", fontsize=13, fontweight="bold", y=0.98)
    plt.tight_layout(rect=[0, 0, 1, 0.96])
    fig.savefig(MAPS_DIR / "02_masks_comparison.png", dpi=180)
    plt.close(fig)

    # 2b. Zoom on Zone_2_SE_Grebnoy_Zeleny (bottom-right quadrant)
    mr, mc = rows // 2, cols // 2
    rs_z2, cs_z2 = slice(mr, rows), slice(mc, cols)
    z2_ext = [gt[0] + mc * gt[1], gt[0] + cols * gt[1], gt[3] + rows * gt[5], gt[3] + mr * gt[5]]
    z2_m_ndwi = metrics["control_zones"]["Zone_2_SE_Grebnoy_Zeleny"]["ndwi_zero"]
    z2_m_rf = metrics["control_zones"]["Zone_2_SE_Grebnoy_Zeleny"]["rf_model"]

    fig, axes = plt.subplots(2, 2, figsize=(12, 10.5), dpi=180)
    zoom_panels = [
        ("Контрольная зона ЮВ: Гребной канал и Зелёный о-в (RGB)", rgb[rs_z2, cs_z2]),
        ("Эталон ESA WorldCover (класс 80)", overlay_mask(rgb[rs_z2, cs_z2], ref[rs_z2, cs_z2], (0.05, 0.72, 0.85), 0.72)),
        (f"Порог NDWI > 0.0 (IoU={z2_m_ndwi['iou']:.3f}, F1={z2_m_ndwi['f1']:.3f})", overlay_mask(rgb[rs_z2, cs_z2], mask_ndwi[rs_z2, cs_z2], (0.95, 0.45, 0.05), 0.72)),
        (f"Модель Random Forest (IoU={z2_m_rf['iou']:.3f}, F1={z2_m_rf['f1']:.3f})", overlay_mask(rgb[rs_z2, cs_z2], mask_ml[rs_z2, cs_z2], (0.10, 0.50, 0.98), 0.72)),
    ]
    for ax, (title, img) in zip(axes.flat, zoom_panels):
        ax.imshow(img, extent=z2_ext)
        ax.set_title(title, fontsize=10, fontweight="bold")
        ax.set_xticks([])
        ax.set_yticks([])
    fig.suptitle("Крупный план контрольного участка: Гребной канал «Дон» и Зелёный остров", fontsize=13, fontweight="bold", y=0.98)
    plt.tight_layout(rect=[0, 0, 1, 0.96])
    fig.savefig(MAPS_DIR / "02b_zoom_grebnoy.png", dpi=180)
    plt.close(fig)

    # 3. Errors map on both control zones (Zone_2 and Zone_4)
    z_slices = {
        "Zone_2_SE_Grebnoy_Zeleny": ("ЮВ: Гребной канал и Зелёный о-в", slice(mr, rows), slice(mc, cols)),
        "Zone_4_NE_Rostovskoe_More": ("СВ: Ростовское море", slice(0, mr), slice(mc, cols)),
    }
    fig, axes = plt.subplots(2, 2, figsize=(12, 10.5), dpi=180)
    for row_idx, (zname, (zlabel, rs, cs)) in enumerate(z_slices.items()):
        zm_ndwi = metrics["control_zones"][zname]["ndwi_zero"]
        zm_rf = metrics["control_zones"][zname]["rf_model"]
        err_ndwi = make_error_image(rgb[rs, cs], ref[rs, cs], mask_ndwi[rs, cs])
        err_rf = make_error_image(rgb[rs, cs], ref[rs, cs], mask_ml[rs, cs])

        axes[row_idx, 0].imshow(err_ndwi)
        axes[row_idx, 0].set_title(
            f"{zlabel}\nNDWI > 0.0: IoU={zm_ndwi['iou']:.3f}, F1={zm_ndwi['f1']:.3f} (FP={zm_ndwi['fp']}, FN={zm_ndwi['fn']})",
            fontsize=9.5,
            fontweight="bold",
        )
        axes[row_idx, 1].imshow(err_rf)
        axes[row_idx, 1].set_title(
            f"{zlabel}\nRandom Forest: IoU={zm_rf['iou']:.3f}, F1={zm_rf['f1']:.3f} (FP={zm_rf['fp']}, FN={zm_rf['fn']})",
            fontsize=9.5,
            fontweight="bold",
        )
        for col_idx in (0, 1):
            axes[row_idx, col_idx].set_xticks([])
            axes[row_idx, col_idx].set_yticks([])

    tp_p = mpatches.Patch(color=(0.08, 0.45, 0.90), label="TP — верно найденная вода")
    fp_p = mpatches.Patch(color=(0.90, 0.15, 0.15), label="FP — ложное срабатывание (застройка/тени)")
    fn_p = mpatches.Patch(color=(0.98, 0.70, 0.05), label="FN — пропуск воды")
    fig.legend(handles=[tp_p, fp_p, fn_p], loc="lower center", ncol=3, frameon=True, fontsize=9.5)
    fig.suptitle("Карта ошибок на контрольных участках: NDWI > 0 против Random Forest", fontsize=13, fontweight="bold", y=0.98)
    plt.tight_layout(rect=[0, 0.05, 1, 0.95])
    fig.savefig(MAPS_DIR / "03_errors_control.png", dpi=180)
    plt.close(fig)

    # 4. Areas by zone + Feature importance
    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(13.5, 6.0), dpi=180)
    short_labels = {
        "Zone_1_SW_Don": "ЮЗ: р. Дон\n(запад)\n[Train]",
        "Zone_2_SE_Grebnoy_Zeleny": "ЮВ: Гребной к-л\nи Зелёный о-в\n[Control]",
        "Zone_3_NW_Severny": "СЗ: Северное\nвдхр. и Темерник\n[Train]",
        "Zone_4_NE_Rostovskoe_More": "СВ: Ростовское\nморе\n[Control]",
    }
    z_labels = [short_labels.get(r["zone_name"], r["zone_name"]) for r in areas]
    ref_ha = [float(r["ref_clean_ha"]) for r in areas]
    ndwi_ha = [float(r["ndwi_clean_ha"]) for r in areas]
    ml_ha = [float(r["ml_clean_ha"]) for r in areas]

    x = np.arange(len(areas))
    w = 0.25
    b1 = ax1.bar(x - w, ref_ha, width=w, color="#0891b2", label="Эталон (WorldCover)")
    b2 = ax1.bar(x, ndwi_ha, width=w, color="#f97316", label="NDWI > 0.0")
    b3 = ax1.bar(x + w, ml_ha, width=w, color="#2563eb", label="Модель (Random Forest)")
    ax1.set_xticks(x)
    ax1.set_xticklabels(z_labels, fontsize=8.5)
    ax1.set_ylabel("Площадь воды, га")
    ax1.set_title("Площадь открытой воды по зонам\n(после очистки < 2000 м²)", fontsize=11, fontweight="bold")
    ax1.grid(axis="y", alpha=0.3, linestyle="--")
    ax1.legend(fontsize=8.5)
    for bars in (b1, b2, b3):
        for bar in bars:
            h = bar.get_height()
            ax1.text(bar.get_x() + bar.get_width() / 2, h + 3, f"{h:.0f}", ha="center", va="bottom", fontsize=7.5)

    imps = list(metrics["feature_importances"].items())[:10][::-1]
    feat_names = [k for k, _ in imps]
    feat_vals = [v * 100.0 for _, v in imps]
    ax2.barh(feat_names, feat_vals, color="#0f766e")
    ax2.set_xlabel("Важность признака, %")
    ax2.set_title("Топ-10 информативных признаков\nмодели Random Forest", fontsize=11, fontweight="bold")
    ax2.grid(axis="x", alpha=0.3, linestyle="--")
    for i, val in enumerate(feat_vals):
        ax2.text(val + 0.4, i, f"{val:.1f}%", va="center", fontsize=8)
    ax2.set_xlim(0, max(feat_vals) * 1.18)

    plt.tight_layout()
    fig.savefig(MAPS_DIR / "04_areas_by_zone.png", dpi=180)
    plt.close(fig)
    print("Generated 5 visualization files in", MAPS_DIR)


if __name__ == "__main__":
    main()
