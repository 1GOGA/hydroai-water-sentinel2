import csv
import hashlib
import json
import platform
import sys
from pathlib import Path

import geopandas as gpd
import numpy as np
import shapely
import sklearn
from osgeo import gdal, ogr, osr
from shapely import wkb

gdal.UseExceptions()
ogr.UseExceptions()

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT / "data"
OUT_DIR = ROOT / "outputs"


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def polygonize_mask(mask_path: Path, crs_epsg: int = 32637) -> gpd.GeoDataFrame:
    src_ds = gdal.Open(str(mask_path))
    band = src_ds.GetRasterBand(1)
    arr = band.ReadAsArray()
    gt = src_ds.GetGeoTransform()
    proj = src_ds.GetProjection()
    rows, cols = arr.shape
    src_ds = None

    binary = (arr == 1).astype(np.uint8)
    mem_driver = gdal.GetDriverByName("MEM")
    mem_ds = mem_driver.Create("", cols, rows, 1, gdal.GDT_Byte)
    mem_ds.SetGeoTransform(gt)
    mem_ds.SetProjection(proj)
    mem_band = mem_ds.GetRasterBand(1)
    mem_band.WriteArray(binary)

    ogr_drv = ogr.GetDriverByName("Memory")
    ogr_ds = ogr_drv.CreateDataSource("mem_poly")
    srs = osr.SpatialReference()
    srs.ImportFromEPSG(crs_epsg)
    layer = ogr_ds.CreateLayer("water", srs=srs, geom_type=ogr.wkbPolygon)
    field_defn = ogr.FieldDefn("val", ogr.OFTInteger)
    layer.CreateField(field_defn)

    # Use mem_band as both source and mask so only pixels == 1 are polygonized
    gdal.Polygonize(mem_band, mem_band, layer, 0, ["8CONNECTED=8"], callback=None)

    geoms = []
    for feat in layer:
        if feat.GetField("val") == 1:
            g = feat.GetGeometryRef()
            if g is not None:
                sg = wkb.loads(bytes(g.ExportToWkb()))
                if not sg.is_valid:
                    sg = shapely.make_valid(sg)
                geoms.append(sg)

    ogr_ds = None
    mem_ds = None

    if not geoms:
        return gpd.GeoDataFrame({"val": []}, geometry=[], crs=f"EPSG:{crs_epsg}")

    gdf = gpd.GeoDataFrame({"val": [1] * len(geoms)}, geometry=geoms, crs=f"EPSG:{crs_epsg}")
    return gdf


def raster_zone_areas_m2(mask_path: Path, zones_gdf: gpd.GeoDataFrame, pixel_area_m2: float) -> dict[str, float]:
    ds = gdal.Open(str(mask_path))
    arr = ds.GetRasterBand(1).ReadAsArray()
    gt = ds.GetGeoTransform()
    rows, cols = arr.shape
    ds = None

    x0, px, _, y0, _, py = gt
    mid_row = rows // 2
    mid_col = cols // 2
    slices = {
        "Zone_1_SW_Don": (slice(mid_row, rows), slice(0, mid_col)),
        "Zone_2_SE_Grebnoy_Zeleny": (slice(mid_row, rows), slice(mid_col, cols)),
        "Zone_3_NW_Severny": (slice(0, mid_row), slice(0, mid_col)),
        "Zone_4_NE_Rostovskoe_More": (slice(0, mid_row), slice(mid_col, cols)),
    }
    res = {}
    for zname in zones_gdf["zone_name"]:
        rs, cs = slices[zname]
        cnt = int(np.sum(arr[rs, cs] == 1))
        res[zname] = cnt * pixel_area_m2
    return res


def process_layer(
    name: str,
    mask_path: Path,
    zones_gdf: gpd.GeoDataFrame,
    min_area_m2: float,
    pixel_area_m2: float,
) -> tuple[gpd.GeoDataFrame, dict]:
    print(f"Vectorizing {name} ({mask_path.name})...")
    raw_gdf = polygonize_mask(mask_path, 32637)
    raw_count = len(raw_gdf)
    raw_gdf["area_m2"] = raw_gdf.geometry.area
    raw_vec_area = float(raw_gdf["area_m2"].sum())

    clean_gdf = raw_gdf[raw_gdf["area_m2"] >= min_area_m2].copy().reset_index(drop=True)
    clean_gdf["poly_id"] = np.arange(1, len(clean_gdf) + 1)
    clean_gdf["area_ha"] = (clean_gdf["area_m2"] / 10000.0).round(4)
    clean_count = len(clean_gdf)
    removed_count = raw_count - clean_count
    removed_area_m2 = float(raw_vec_area - clean_gdf["area_m2"].sum())

    inter = gpd.overlay(clean_gdf[["poly_id", "geometry"]], zones_gdf[["zone_id", "zone_name", "split", "geometry"]], how="intersection")
    inter["frag_area_m2"] = inter.geometry.area
    clean_by_zone = inter.groupby("zone_name")["frag_area_m2"].sum().to_dict()
    raster_by_zone = raster_zone_areas_m2(mask_path, zones_gdf, pixel_area_m2)

    print(
        f"  {name}: raw_polys={raw_count}, clean_polys={clean_count} (removed {removed_count}, {removed_area_m2:.0f} m2), "
        f"clean_area={clean_gdf['area_m2'].sum() / 10000:.2f} ha"
    )
    summary = {
        "raw_polygons": int(raw_count),
        "clean_polygons": int(clean_count),
        "removed_polygons": int(removed_count),
        "removed_area_m2": round(removed_area_m2, 2),
        "raster_by_zone": raster_by_zone,
        "clean_by_zone": {z: float(clean_by_zone.get(z, 0.0)) for z in zones_gdf["zone_name"]},
    }
    return clean_gdf, summary


def main() -> None:
    cfg = json.loads((ROOT / "config.json").read_text(encoding="utf-8"))
    min_area = float(cfg["min_component_area_m2"])
    px = float(cfg["pixel_size_m"])
    pixel_area_m2 = px * px

    zones_gdf = gpd.read_file(DATA_DIR / "zones.gpkg")

    ml_clean, ml_sum = process_layer("ML (Random Forest)", OUT_DIR / "mask_ml.tif", zones_gdf, min_area, pixel_area_m2)
    ndwi_clean, ndwi_sum = process_layer("NDWI > 0", OUT_DIR / "mask_ndwi.tif", zones_gdf, min_area, pixel_area_m2)
    ref_clean, ref_sum = process_layer("Reference (WorldCover)", DATA_DIR / "ref_water.tif", zones_gdf, min_area, pixel_area_m2)

    ml_clean.to_file(OUT_DIR / "water_ml_clean.gpkg", driver="GPKG")
    ml_clean.to_file(OUT_DIR / "water_ml_clean.geojson", driver="GeoJSON")
    ndwi_clean.to_file(OUT_DIR / "water_ndwi_clean.gpkg", driver="GPKG")

    csv_path = OUT_DIR / "areas_by_zone.csv"
    rows_out = []
    for _, zrow in zones_gdf.iterrows():
        zn = zrow["zone_name"]
        rows_out.append(
            {
                "zone_id": int(zrow["zone_id"]),
                "zone_name": zn,
                "label_ru": zrow["label_ru"],
                "split": zrow["split"],
                "ref_raster_m2": round(ref_sum["raster_by_zone"][zn], 2),
                "ref_clean_m2": round(ref_sum["clean_by_zone"][zn], 2),
                "ref_clean_ha": round(ref_sum["clean_by_zone"][zn] / 10000.0, 4),
                "ndwi_raster_m2": round(ndwi_sum["raster_by_zone"][zn], 2),
                "ndwi_clean_m2": round(ndwi_sum["clean_by_zone"][zn], 2),
                "ndwi_clean_ha": round(ndwi_sum["clean_by_zone"][zn] / 10000.0, 4),
                "ml_raster_m2": round(ml_sum["raster_by_zone"][zn], 2),
                "ml_clean_m2": round(ml_sum["clean_by_zone"][zn], 2),
                "ml_clean_ha": round(ml_sum["clean_by_zone"][zn] / 10000.0, 4),
            }
        )

    with csv_path.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=list(rows_out[0].keys()))
        writer.writeheader()
        writer.writerows(rows_out)

    metrics = json.loads((OUT_DIR / "metrics.json").read_text(encoding="utf-8"))
    tracked_files = [
        DATA_DIR / "s2_bands.tif",
        DATA_DIR / "s2_scl.tif",
        DATA_DIR / "ref_water.tif",
        DATA_DIR / "zones.gpkg",
        OUT_DIR / "model_rf.joblib",
        OUT_DIR / "mask_ndwi.tif",
        OUT_DIR / "mask_ml.tif",
        OUT_DIR / "water_ml_clean.gpkg",
        OUT_DIR / "areas_by_zone.csv",
    ]

    passport = {
        "project_name": cfg["project_name"],
        "region_name": cfg["region_name"],
        "scene_id": cfg["scene_id"],
        "crs": cfg["crs"],
        "config": cfg,
        "environment": {
            "python": sys.version.split()[0],
            "platform": platform.platform(),
            "gdal": gdal.__version__,
            "geopandas": gpd.__version__,
            "shapely": shapely.__version__,
            "scikit_learn": sklearn.__version__,
        },
        "files_sha256": {
            str(p.relative_to(ROOT)).replace("\\", "/"): sha256_file(p)
            for p in tracked_files
            if p.exists()
        },
        "vectorization_summary": {
            "ml_rf": {k: v for k, v in ml_sum.items() if k not in ("raster_by_zone", "clean_by_zone")},
            "ndwi_zero": {k: v for k, v in ndwi_sum.items() if k not in ("raster_by_zone", "clean_by_zone")},
            "reference": {k: v for k, v in ref_sum.items() if k not in ("raster_by_zone", "clean_by_zone")},
        },
        "metrics_control_test": metrics["splits"]["control_test"],
        "areas_by_zone": rows_out,
    }
    (OUT_DIR / "passport.json").write_text(json.dumps(passport, ensure_ascii=False, indent=2), encoding="utf-8")

    print("\n=== Zonal Area Summary (ha, after 2000 m2 cleanup) ===")
    for r in rows_out:
        print(
            f"  {r['zone_name']:28s} [{r['split']:12s}]: Ref={r['ref_clean_ha']:7.2f} ha | "
            f"NDWI={r['ndwi_clean_ha']:7.2f} ha | ML={r['ml_clean_ha']:7.2f} ha"
        )


if __name__ == "__main__":
    main()
