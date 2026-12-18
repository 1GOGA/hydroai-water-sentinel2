import json
import math
import os
import subprocess
from pathlib import Path

import numpy as np
import requests
from osgeo import gdal
from pyproj import Transformer

gdal.UseExceptions()

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT / "data"
DATA_DIR.mkdir(parents=True, exist_ok=True)


def run_gdalwarp(src_url: str, dst_path: Path, bounds: tuple[float, float, float, float], crs: str, pixel_size: float, resampling: str) -> None:
    xmin, ymin, xmax, ymax = bounds
    vsi_path = f"/vsicurl/{src_url}"
    cmd = [
        "gdalwarp",
        "-overwrite",
        "-t_srs", crs,
        "-te", str(xmin), str(ymin), str(xmax), str(ymax),
        "-tr", str(pixel_size), str(pixel_size),
        "-tap",
        "-r", resampling,
        "-co", "COMPRESS=DEFLATE",
        vsi_path,
        str(dst_path),
    ]
    env = os.environ.copy()
    env["GDAL_DISABLE_READDIR_ON_OPEN"] = "EMPTY_DIR"
    env["CPL_VSIL_CURL_ALLOWED_EXTENSIONS"] = ".tif"
    env["GDAL_HTTP_TIMEOUT"] = "60"
    env["GDAL_HTTP_MAX_RETRY"] = "3"
    print(f"Downloading {dst_path.name} ({resampling})...")
    subprocess.run(cmd, env=env, check=True)


def get_scale_offset(asset: dict) -> tuple[float, float, float]:
    bands_meta = asset.get("raster:bands", [])
    if bands_meta:
        meta = bands_meta[0]
        scale = float(meta.get("scale", 0.0001))
        offset = float(meta.get("offset", 0.0))
        nodata = float(meta.get("nodata", 0))
        return scale, offset, nodata
    return 0.0001, 0.0, 0.0


def main() -> None:
    cfg = json.loads((ROOT / "config.json").read_text(encoding="utf-8"))
    scene_id = cfg["scene_id"]
    stac_url = cfg["stac_url"]
    wc_url = cfg["worldcover_url"]
    bbox_wgs84 = cfg["bbox_wgs84"]
    crs = cfg["crs"]
    px = float(cfg["pixel_size_m"])

    print(f"Fetching STAC metadata for {scene_id}...")
    resp = requests.post(
        stac_url,
        json={"collections": ["sentinel-2-l2a"], "ids": [scene_id]},
        timeout=30,
    )
    resp.raise_for_status()
    data = resp.json()
    features = data.get("features", [])
    if not features:
        raise RuntimeError(f"Scene {scene_id} not found in STAC")
    item = features[0]
    (DATA_DIR / "stac_item.json").write_text(json.dumps(item, ensure_ascii=False, indent=2), encoding="utf-8")

    transformer = Transformer.from_crs("EPSG:4326", crs, always_xy=True)
    xs, ys = transformer.transform(
        [bbox_wgs84[0], bbox_wgs84[2], bbox_wgs84[0], bbox_wgs84[2]],
        [bbox_wgs84[1], bbox_wgs84[1], bbox_wgs84[3], bbox_wgs84[3]],
    )
    xmin = math.floor(min(xs) / px) * px
    ymin = math.floor(min(ys) / px) * px
    xmax = math.ceil(max(xs) / px) * px
    ymax = math.ceil(max(ys) / px) * px
    bounds = (xmin, ymin, xmax, ymax)
    print(f"Target bounds in {crs}: {bounds}")

    assets = item["assets"]
    band_specs = [
        ("blue", "near"),
        ("green", "near"),
        ("red", "near"),
        ("nir", "near"),
        ("swir16", "bilinear"),
        ("swir22", "bilinear"),
    ]

    tmp_files = []
    sr_arrays = []
    geo_transform = None
    projection = None
    rows = cols = None

    for band_name, resampling in band_specs:
        asset = assets[band_name]
        tmp_path = DATA_DIR / f"_tmp_{band_name}.tif"
        tmp_files.append(tmp_path)
        run_gdalwarp(asset["href"], tmp_path, bounds, crs, px, resampling)

        ds = gdal.Open(str(tmp_path))
        arr = ds.GetRasterBand(1).ReadAsArray().astype(np.float32)
        if geo_transform is None:
            geo_transform = ds.GetGeoTransform()
            projection = ds.GetProjection()
            rows, cols = arr.shape
        ds = None

        scale, stac_offset, nodata_val = get_scale_offset(asset)
        valid_raw = arr[arr != nodata_val]
        p1 = float(np.percentile(valid_raw, 1)) if valid_raw.size > 0 else 0.0
        eff_offset = stac_offset if (stac_offset < 0 and p1 > 1000.0) else 0.0
        print(f"  {band_name}: scale={scale}, stac_offset={stac_offset}, p1={p1:.1f}, eff_offset={eff_offset}, raw=[{arr.min():.1f}, {arr.max():.1f}]")
        invalid = arr == nodata_val
        sr = np.clip(arr * scale + eff_offset, 0.0, 1.0).astype(np.float32)
        sr[invalid] = -1.0
        sr_arrays.append(sr)

    bands_out = DATA_DIR / "s2_bands.tif"
    driver = gdal.GetDriverByName("GTiff")
    out_ds = driver.Create(str(bands_out), cols, rows, len(band_specs), gdal.GDT_Float32, options=["COMPRESS=DEFLATE", "TILED=YES"])
    out_ds.SetGeoTransform(geo_transform)
    out_ds.SetProjection(projection)
    for idx, (band_name, _) in enumerate(band_specs, start=1):
        b = out_ds.GetRasterBand(idx)
        b.SetDescription(band_name)
        b.SetNoDataValue(-1.0)
        b.WriteArray(sr_arrays[idx - 1])
    out_ds.FlushCache()
    out_ds = None

    for tmp in tmp_files:
        if tmp.exists():
            tmp.unlink()

    scl_path = DATA_DIR / "s2_scl.tif"
    if not scl_path.exists():
        run_gdalwarp(assets["scl"]["href"], scl_path, bounds, crs, px, "near")

    rgb_path = DATA_DIR / "s2_rgb.tif"
    if not rgb_path.exists():
        run_gdalwarp(assets["visual"]["href"], rgb_path, bounds, crs, px, "near")

    ref_path = DATA_DIR / "ref_water.tif"
    if not ref_path.exists():
        wc_tmp = DATA_DIR / "_tmp_worldcover.tif"
        run_gdalwarp(wc_url, wc_tmp, bounds, crs, px, "near")
        wc_ds = gdal.Open(str(wc_tmp))
        wc_arr = wc_ds.GetRasterBand(1).ReadAsArray()
        wc_gt = wc_ds.GetGeoTransform()
        wc_proj = wc_ds.GetProjection()
        wc_ds = None

        ref_water = (wc_arr == 80).astype(np.uint8)
        ref_ds = driver.Create(str(ref_path), cols, rows, 1, gdal.GDT_Byte, options=["COMPRESS=DEFLATE", "TILED=YES"])
        ref_ds.SetGeoTransform(wc_gt)
        ref_ds.SetProjection(wc_proj)
        ref_band = ref_ds.GetRasterBand(1)
        ref_band.SetDescription("ref_water")
        ref_band.SetNoDataValue(255)
        ref_band.WriteArray(ref_water)
        ref_ds.FlushCache()
        ref_ds = None
        if wc_tmp.exists():
            wc_tmp.unlink()
    else:
        rds = gdal.Open(str(ref_path))
        ref_water = rds.GetRasterBand(1).ReadAsArray()
        rds = None

    scl_ds = gdal.Open(str(scl_path))
    scl_arr = scl_ds.GetRasterBand(1).ReadAsArray()
    scl_ds = None

    cloud_mask = np.isin(scl_arr, [0, 1, 3, 8, 9, 10])
    green_sr, nir_sr = sr_arrays[1], sr_arrays[3]
    ndwi_check = (green_sr - nir_sr) / (green_sr + nir_sr + 1e-6)
    water_ndwi_med = float(np.median(ndwi_check[(ref_water == 1) & (green_sr >= 0) & (nir_sr >= 0)]))
    land_ndwi_med = float(np.median(ndwi_check[(ref_water == 0) & (green_sr >= 0) & (nir_sr >= 0)]))

    print("\n=== Data Preparation Summary ===")
    print(f"Raster size: {rows} rows x {cols} cols ({rows * cols} pixels)")
    for idx, (band_name, _) in enumerate(band_specs):
        valid_vals = sr_arrays[idx][sr_arrays[idx] >= 0]
        print(f"  {band_name:7s}: min={valid_vals.min():.4f}, median={np.median(valid_vals):.4f}, max={valid_vals.max():.4f}")
    print(f"NDWI median: water={water_ndwi_med:.4f}, land={land_ndwi_med:.4f}")
    print(f"Invalid/Cloud/Shadow (SCL in {{0,1,3,8,9,10}}): {int(cloud_mask.sum())} px ({cloud_mask.mean() * 100:.2f}%)")
    print(f"ESA WorldCover water (class 80): {int(ref_water.sum())} px ({ref_water.mean() * 100:.2f}%, {ref_water.sum() * 100 / 10000:.2f} ha)")


if __name__ == "__main__":
    main()
