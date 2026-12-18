"""Fetch real 6-band Sentinel-2 L2A GeoTIFF patches for Krasnodar, Azov, and Volgograd
to demonstrate spatial transferability of the trained Random Forest model beyond Rostov-on-Don.
"""

import json
import math
import os
import shutil
import subprocess
import time
from pathlib import Path

import numpy as np
import requests
from osgeo import gdal
from PIL import Image
from pyproj import Transformer
from scipy.ndimage import uniform_filter

gdal.UseExceptions()

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT / "data"
OUT_DIR = ROOT / "outputs"
SAMPLES_DIR = OUT_DIR / "sample_patches"
SAMPLES_DIR.mkdir(parents=True, exist_ok=True)
DEFENSE_DEMO_DIR = ROOT.parent / "Примеры_для_проверки_на_защите"
DEFENSE_DEMO_DIR.mkdir(parents=True, exist_ok=True)

STAC_URL = "https://earth-search.aws.element84.com/v1/search"
BAND_SPECS = [
    ("blue", "near"),
    ("green", "near"),
    ("red", "near"),
    ("nir", "near"),
    ("swir16", "bilinear"),
    ("swir22", "bilinear"),
]


def run_gdalwarp(src_url: str, dst_path: Path, bounds: tuple[float, float, float, float], crs: str, px: float, resampling: str) -> None:
    xmin, ymin, xmax, ymax = bounds
    vsi_path = f"/vsicurl/{src_url}"
    cmd = [
        "gdalwarp",
        "-overwrite",
        "-t_srs", crs,
        "-te", str(xmin), str(ymin), str(xmax), str(ymax),
        "-tr", str(px), str(px),
        "-tap",
        "-r", resampling,
        "-co", "COMPRESS=NONE",
        vsi_path,
        str(dst_path),
    ]
    env = os.environ.copy()
    env["GDAL_DISABLE_READDIR_ON_OPEN"] = "EMPTY_DIR"
    env["CPL_VSIL_CURL_ALLOWED_EXTENSIONS"] = ".tif"
    env["GDAL_HTTP_TIMEOUT"] = "60"
    env["GDAL_HTTP_MAX_RETRY"] = "3"
    subprocess.run(cmd, env=env, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def get_scale_offset(asset: dict) -> tuple[float, float, float]:
    bands_meta = asset.get("raster:bands", [])
    if bands_meta:
        meta = bands_meta[0]
        return float(meta.get("scale", 0.0001)), float(meta.get("offset", 0.0)), float(meta.get("nodata", 0))
    return 0.0001, 0.0, 0.0


def find_clear_item(lon: float, lat: float, date_range: str = "2025-07-01T00:00:00Z/2025-09-25T23:59:59Z", scene_id: str | None = None) -> dict:
    payload = (
        {"collections": ["sentinel-2-l2a"], "ids": [scene_id]}
        if scene_id
        else {
            "collections": ["sentinel-2-l2a"],
            "bbox": [lon - 0.02, lat - 0.02, lon + 0.02, lat + 0.02],
            "datetime": date_range,
            "query": {"eo:cloud_cover": {"lt": 12}},
            "limit": 8,
        }
    )
    resp = requests.post(STAC_URL, json=payload, timeout=30)
    resp.raise_for_status()
    feats = resp.json().get("features", [])
    if not feats:
        raise RuntimeError(f"No clear Sentinel-2 scene found near ({lon}, {lat})")
    feats.sort(key=lambda f: float(f.get("properties", {}).get("eo:cloud_cover", 100.0)))
    return feats[0]


def fetch_city_patch(
    city_id: str,
    title: str,
    subtitle: str,
    lon: float,
    lat: float,
    crs: str,
    filename: str,
    size_px: int = 384,
    stac_item: dict | None = None,
) -> dict:
    px = 10.0
    if stac_item is None:
        stac_item = find_clear_item(lon, lat)
    scene_id = stac_item["id"]
    date_str = stac_item.get("properties", {}).get("datetime", "")[:10]
    cloud = stac_item.get("properties", {}).get("eo:cloud_cover", 0.0)
    print(f"\n[{city_id}] Using scene {scene_id} ({date_str}, tile cloud={cloud:.2f}%)")

    tr = Transformer.from_crs("EPSG:4326", crs, always_xy=True)
    cx, cy = tr.transform(lon, lat)
    half = (size_px * px) / 2.0
    xmin = math.floor((cx - half) / px) * px
    ymin = math.floor((cy - half) / px) * px
    xmax = xmin + size_px * px
    ymax = ymin + size_px * px
    bounds = (xmin, ymin, xmax, ymax)

    assets = stac_item["assets"]
    sr_arrays = []
    gt = proj = None
    for bname, resamp in BAND_SPECS:
        tmp = SAMPLES_DIR / f"_tmp_{city_id}_{bname}.tif"
        print(f"  downloading {bname}...")
        run_gdalwarp(assets[bname]["href"], tmp, bounds, crs, px, resamp)
        ds = gdal.Open(str(tmp))
        arr = ds.GetRasterBand(1).ReadAsArray().astype(np.float32)[:size_px, :size_px]
        if gt is None:
            gt = ds.GetGeoTransform()
            proj = ds.GetProjection()
        ds = None
        tmp.unlink(missing_ok=True)

        scale, stac_off, nodata = get_scale_offset(assets[bname])
        vraw = arr[arr != nodata]
        p1 = float(np.percentile(vraw, 1)) if vraw.size > 0 else 0.0
        eff_off = stac_off if (stac_off < 0 and p1 > 1000.0) else 0.0
        sr = np.clip(arr * scale + eff_off, 0.0, 1.0).astype(np.float32)
        sr[arr == nodata] = 0.0
        sr_arrays.append(sr)

    # Check SCL cloud pixels inside the exact patch
    scl_tmp = SAMPLES_DIR / f"_tmp_{city_id}_scl.tif"
    run_gdalwarp(assets["scl"]["href"], scl_tmp, bounds, crs, px, "near")
    ds_s = gdal.Open(str(scl_tmp))
    scl = ds_s.GetRasterBand(1).ReadAsArray()[:size_px, :size_px]
    ds_s = None
    scl_tmp.unlink(missing_ok=True)
    bad_pct = float(np.mean(np.isin(scl, [0, 1, 3, 8, 9, 10])) * 100.0)
    print(f"  patch invalid/cloud={bad_pct:.2f}%")

    # Save 6-band Float32 uncompressed GeoTIFF (INTERLEAVE=BAND)
    out_tif = SAMPLES_DIR / filename
    drv = gdal.GetDriverByName("GTiff")
    ods = drv.Create(str(out_tif), size_px, size_px, 6, gdal.GDT_Float32, options=["COMPRESS=NONE", "INTERLEAVE=BAND"])
    ods.SetGeoTransform(gt)
    ods.SetProjection(proj)
    for idx, (bname, _) in enumerate(BAND_SPECS, start=1):
        bd = ods.GetRasterBand(idx)
        bd.SetDescription(bname)
        bd.WriteArray(sr_arrays[idx - 1])
    ods.FlushCache()
    ods = None

    # Save crisp natural RGB preview PNG for defense inspection
    bands6 = np.stack(sr_arrays, axis=0)
    rgb = np.stack([bands6[2], bands6[1], bands6[0]], axis=-1)
    rgb_u8 = np.clip(np.round((np.clip(rgb / 0.25, 0.0, 1.0) ** 0.72) * 255.0), 0, 255).astype(np.uint8)
    rgb_png = SAMPLES_DIR / filename.replace(".tif", "_rgb.png")
    Image.fromarray(rgb_u8, mode="RGB").save(rgb_png, optimize=True)

    return {
        "id": city_id,
        "title": title,
        "subtitle": subtitle,
        "scene_id": scene_id,
        "date": date_str,
        "crs": crs,
        "size_px": size_px,
        "invalid_pct": round(bad_pct, 2),
        "filename": filename,
        "bands6": bands6,
    }


def verify_rf_on_patch(rf: dict[str, np.ndarray], bands6: np.ndarray) -> tuple[float, float, float]:
    t0 = time.perf_counter()
    blue, green, red, nir, swir16, swir22 = [bands6[i] for i in range(6)]
    eps = 1e-6
    ndwi = (green - nir) / (green + nir + eps)
    mndwi = (green - swir16) / (green + swir16 + eps)
    ndvi = (nir - red) / (nir + red + eps)
    ndbi = (swir16 - nir) / (swir16 + nir + eps)
    feats = np.stack(
        [
            blue, green, red, nir, swir16, swir22,
            ndwi, mndwi, ndvi, ndbi,
            uniform_filter(ndwi, size=3, mode="nearest"),
            uniform_filter(mndwi, size=3, mode="nearest"),
            uniform_filter(nir, size=3, mode="nearest"),
        ],
        axis=-1,
    ).reshape(-1, 13)

    cl, cr, feat, thr, prob, roots = (
        rf["children_left"], rf["children_right"], rf["feature"],
        rf["threshold"], rf["prob_water"], rf["tree_roots"],
    )
    X64_T = np.ascontiguousarray(feats.T, dtype=np.float64)
    n = X64_T.shape[1]
    acc = np.zeros(n, dtype=np.float64)
    all_px = np.arange(n, dtype=np.int32)
    for r in roots:
        px = all_px
        node = np.full(n, int(r), dtype=np.int32)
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
    probs = acc / float(len(roots))
    rf_ha = float(np.sum(probs >= 0.5) * 0.01)
    ndwi_ha = float(np.sum(ndwi > 0.0) * 0.01)
    ms = (time.perf_counter() - t0) * 1000.0
    return ndwi_ha, rf_ha, ms


def main() -> None:
    rf_np = np.load(OUT_DIR / "model_rf_numpy.npz")
    rf = {k: rf_np[k] for k in rf_np.files}
    local_item = json.loads((DATA_DIR / "stac_item.json").read_text(encoding="utf-8"))

    # Use 320x320 (3.2 x 3.2 km, ~2.5s inference) or 384x384; benchmark first
    size_px = 320
    krasnodar_item = find_clear_item(38.985, 45.012, scene_id="S2C_37TDK_20250906_0_L2A")
    specs = [
        ("krasnodar", "Краснодар · р. Кубань", "Излучина р. Кубань, озёра и городская застройка Краснодара (модель обучена на Ростове)", 38.985, 45.012, "EPSG:32637", "krasnodar_kuban_320x320.tif", krasnodar_item),
        ("azov", "Азов · дельта Дона", "г. Азов, порт и рукава дельты Дона в 30 км от Ростова (западная часть сцены)", 39.420, 47.112, "EPSG:32637", "azov_delta_320x320.tif", local_item),
        ("volgograd", "Волгоград · р. Волга", "Центр Волгограда, набережная Волги и промышленная застройка (совершенно другая река и проекция UTM 38N)", 44.540, 48.712, "EPSG:32638", "volgograd_volga_320x320.tif", None),
    ]

    manifest = []
    for cid, title, sub, lon, lat, crs, fname, item in specs:
        info = fetch_city_patch(cid, title, sub, lon, lat, crs, fname, size_px=size_px, stac_item=item)
        bands6 = info.pop("bands6")
        ndwi_ha, rf_ha, ms = verify_rf_on_patch(rf, bands6)
        info["preview_ndwi_ha"] = round(ndwi_ha, 2)
        info["preview_rf_ha"] = round(rf_ha, 2)
        print(f"  -> RF verify: NDWI={ndwi_ha:.2f} ha, RF={rf_ha:.2f} ha, inference={ms:.1f} ms")
        manifest.append(info)

    # Include Rostov sample patches in manifest reference
    manifest.extend([
        {
            "id": "rostov_zone4",
            "title": "Ростов · Zone_4 (Промзона)",
            "subtitle": "Северо-восток Ростова: Ростовское море и крыши промзоны",
            "scene_id": local_item["id"],
            "date": "2025-09-01",
            "crs": "EPSG:32637",
            "size_px": 256,
            "filename": "zone4_promzona_256x256.tif",
        },
        {
            "id": "rostov_zone2",
            "title": "Ростов · Zone_2 (Гребной канал)",
            "subtitle": "Юго-восток Ростова: Гребной канал и Зелёный остров",
            "scene_id": local_item["id"],
            "date": "2025-09-01",
            "crs": "EPSG:32637",
            "size_px": 256,
            "filename": "zone2_grebnoy_256x256.tif",
        },
    ])
    (SAMPLES_DIR / "samples_manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")

    # Populate clean defense demo folder Примеры_для_проверки_на_защите\
    copies = [
        ("krasnodar_kuban_320x320.tif", "01_Краснодар_Кубань_Sentinel2_6ch.tif"),
        ("krasnodar_kuban_320x320_rgb.png", "01_Краснодар_RGB_фото.png"),
        ("azov_delta_320x320.tif", "02_Азов_Дельта_Дона_Sentinel2_6ch.tif"),
        ("azov_delta_320x320_rgb.png", "02_Азов_RGB_фото.png"),
        ("volgograd_volga_320x320.tif", "03_Волгоград_Волга_Sentinel2_6ch.tif"),
        ("volgograd_volga_320x320_rgb.png", "03_Волгоград_RGB_фото.png"),
        ("zone4_promzona_256x256.tif", "04_Ростов_Zone4_Промзона_6ch.tif"),
        ("zone2_grebnoy_256x256.tif", "05_Ростов_Zone2_Гребной_6ch.tif"),
    ]
    for src_name, dst_name in copies:
        src_p = SAMPLES_DIR / src_name
        if src_p.exists():
            shutil.copy2(src_p, DEFENSE_DEMO_DIR / dst_name)

    readme = (
        "ПРИМЕРЫ ДЛЯ ПРОВЕРКИ МОДЕЛИ НА ЗАЩИТЕ (ДРУГИЕ ГОРОДА И УЧАСТКИ)\n"
        "==================================================================\n\n"
        "Здесь лежат реальные 6-канальные снимки Sentinel-2 L2A (B02, B03, B04, NIR, SWIR16, SWIR22)\n"
        "из разных городов России. Обученная на Ростове модель Random Forest (120 деревьев)\n"
        "работает с ними без переобучения!\n\n"
        "КАК ПОКАЗАТЬ КОМИССИИ ЗА 5 СЕКУНД:\n"
        "1. Запустите сайт: Защита_Проекта_Вода_Ростов\\05_Веб_приложение_и_Сервис\\Запустить_Сайт_Проекта.cmd\n"
        "2. Откройте раздел «Живой расчёт модели на любом кадре».\n"
        "3. Вариант А: просто нажмите кнопку «Краснодар · р. Кубань», «Азов · дельта Дона» или «Волгоград · р. Волга».\n"
        "4. Вариант Б (эффектно мышкой): перетащите любой .tif файл из этой папки прямо в рамку\n"
        "   загрузки на сайте (Drag & Drop) — модель за ~2–3 секунды выделит реку и уберёт крыши!\n\n"
        "Примечание: рядом с .tif лежат *_RGB_фото.png — обычные картинки для просмотра глазами\n"
        "(их тоже можно бросить на сайт — сайт честно предупредит про 3 канала и покажет RGB-превью).\n"
    )
    (DEFENSE_DEMO_DIR / "КАК_ПРОВЕРИТЬ_НА_ЗАЩИТЕ.txt").write_text(readme, encoding="utf-8")
    print("\nPopulated defense demo folder:", DEFENSE_DEMO_DIR)


if __name__ == "__main__":
    main()
