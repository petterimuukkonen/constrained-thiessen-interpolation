"""
Routine 2: variable-specific areal interpolation from source polygons
(e.g. postal code areas) to target polygons (e.g. the school polygons
produced by 01_build_zones.py).

Rules (one row per source field in RULES_CSV)
  sum            extensive variable (count or additive total):
                 X_i = sum_j x_j * w_ij                         (Equation 3)
  weighted_mean  intensive variable (mean or median-based indicator) with a
                 base count n_j given in weight_field:
                 R_i = sum_j r_j n_j w_ij / sum_j n_j w_ij      (Equation 5)
  ignore         identifiers and metadata; not transferred
where w_ij = area(P_j intersect T_i) / area(P_j)                (Equation 2).

Values that are null, non-finite or listed in MISSING_VALUES are excluded,
not treated as zero. Weights are not renormalised where a source polygon is
only partly covered by target polygons. The script stops if the summed weight
of any source polygon exceeds 1 + COVERAGE_TOLERANCE (overlapping targets).

Default data (Finland)
  Source polygons and statistics come from Statistics Finland's Paavo postal
  code dataset, downloaded from the open WFS (CC BY 4.0) and cached locally on
  the first run; the transfer rules for its 2026 release are in
  rules/paavo_2026.csv. Any other source polygons can be used by setting
  SOURCE_PATH and a matching rules file.

How to run: as for 01_build_zones.py (QGIS Python console or python3).
Apart from the optional WFS download, the script reads and writes local files
only. It stores no user or login information.
License: MIT (see LICENSE).
"""

# =============================================================================
# SETTINGS - edit these for your own data
# =============================================================================
SETTINGS = {
    "PROJECT_DIR": None,      # None = repository root

    # --- Target polygons (output of 01_build_zones.py) ---------------------
    "TARGET_PATH": "output/school_polygons_1_6.gpkg|layername=school_polygons",

    # --- Source polygons with statistics -----------------------------------
    # None = download the Paavo postal code dataset from Statistics Finland's
    # WFS (settings below). Otherwise a local file, e.g. "data/paavo_2026.gpkg".
    "SOURCE_PATH": None,
    "SOURCE_WFS_URL": "https://geo.stat.fi/geoserver/postialue/wfs",
    "SOURCE_WFS_LAYER": "postialue:pno_tilasto_2026",
    "SOURCE_CACHE": "data/cache/paavo_2026.gpkg",

    # --- Transfer rules ----------------------------------------------------
    "RULES_CSV": "rules/paavo_2026.csv",
    "MISSING_VALUES": [-1],          # suppression codes treated as unavailable

    "CRS": "EPSG:3067",              # projected CRS in metres for areas
    "SLIVER_AREA": 0.01,             # intersections <= this (m2) are discarded
    "COVERAGE_TOLERANCE": 1e-6,

    # --- Output ------------------------------------------------------------
    "OUTPUT_GPKG": "output/school_polygons_1_6_statistics.gpkg",
    "OUTPUT_LAYER": "school_polygons_statistics",
    # Optional prefix for transferred fields, e.g. "src_"; "" keeps original names.
    "FIELD_PREFIX": "",
}
# =============================================================================

import csv
import math
import os

from qgis.core import (
    QgsApplication, QgsCoordinateReferenceSystem, QgsCoordinateTransform,
    QgsFeature, QgsField, QgsFields, QgsGeometry, QgsProject, QgsSpatialIndex,
    QgsVectorFileWriter, QgsVectorLayer, QgsWkbTypes,
)
from qgis.PyQt.QtCore import QVariant


def log(msg):
    print(msg, flush=True)


def project_dir(settings):
    if settings["PROJECT_DIR"]:
        return os.path.abspath(settings["PROJECT_DIR"])
    try:
        return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    except NameError:
        return os.getcwd()


def resolve(base, path):
    file_part, sep, rest = path.partition("|")
    if not os.path.isabs(file_part):
        file_part = os.path.join(base, file_part)
    return file_part + sep + rest


def load_layer(uri, name):
    layer = QgsVectorLayer(uri, name, "ogr")
    if not layer.isValid():
        raise RuntimeError(f"Cannot open layer '{name}': {uri}")
    return layer


def load_or_download(base, path, url, typename, cache, name, crs_id):
    """Return a local layer; if path is None, download the WFS layer `typename`
    once as GeoJSON and keep a local GeoPackage copy in `cache`."""
    if path:
        return load_layer(resolve(base, path), name)
    cache_path = resolve(base, cache)
    if not os.path.exists(cache_path):
        import tempfile
        import urllib.parse
        import urllib.request
        query = urllib.parse.urlencode({
            "service": "WFS", "version": "2.0.0", "request": "GetFeature",
            "typeNames": typename, "srsName": crs_id,
            "outputFormat": "application/json"})
        log(f"Downloading {typename} from {url} ...")
        os.makedirs(os.path.dirname(cache_path), exist_ok=True)
        with tempfile.TemporaryDirectory() as tmp:
            tmp_json = os.path.join(tmp, "download.geojson")
            with urllib.request.urlopen(f"{url}?{query}", timeout=600) as resp, \
                    open(tmp_json, "wb") as fh:
                fh.write(resp.read())
            wfs = QgsVectorLayer(tmp_json, name, "ogr")
            if not wfs.isValid() or wfs.featureCount() == 0:
                raise RuntimeError(f"WFS download failed: {url} {typename}")
            from qgis.core import QgsCoordinateReferenceSystem
            wfs.setCrs(QgsCoordinateReferenceSystem(crs_id))
            opts = QgsVectorFileWriter.SaveVectorOptions()
            opts.driverName = "GPKG"
            err = QgsVectorFileWriter.writeAsVectorFormatV3(
                wfs, cache_path, QgsProject.instance().transformContext(), opts)
            if err[0] != QgsVectorFileWriter.NoError:
                raise RuntimeError(f"Cannot write cache {cache_path}: {err}")
            log(f"Saved {wfs.featureCount()} features to {cache_path}")
    return load_layer(cache_path, name)


def read_rules(path, source_fields):
    rules = {}
    with open(path, newline="", encoding="utf-8") as fh:
        for row in csv.DictReader(fh):
            field, rule = row["field"].strip(), row["rule"].strip()
            if rule not in ("sum", "weighted_mean", "ignore"):
                raise RuntimeError(f"Unknown rule '{rule}' for field '{field}'")
            if rule == "weighted_mean" and not row.get("weight_field", "").strip():
                raise RuntimeError(f"Field '{field}' needs a weight_field")
            rules[field] = (rule, row.get("weight_field", "").strip())
    names = [f.name() for f in source_fields]
    active = {}
    for field, (rule, wf) in rules.items():
        if rule == "ignore":
            continue
        if field not in names:
            log(f"  note: field '{field}' not in source data; skipped")
            continue
        if rule == "weighted_mean" and wf not in names:
            raise RuntimeError(f"Weight field '{wf}' for '{field}' not in source data")
        active[field] = (rule, wf)
    for n in names:
        if n not in rules:
            log(f"  note: source field '{n}' has no rule; not transferred")
    return active


def value(v, missing):
    """Return v as float, or None if null, non-numeric, non-finite or a missing code."""
    if v is None:
        return None
    try:
        x = float(v)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(x) or x in missing:
        return None
    return x


def valid_geometry(g):
    if g.isGeosValid():
        return g
    return g.makeValid()


def main(s=SETTINGS):
    base = project_dir(s)
    crs = QgsCoordinateReferenceSystem(s["CRS"])
    if crs.isGeographic():
        raise RuntimeError("CRS must be projected (metres).")
    tgt = load_layer(resolve(base, s["TARGET_PATH"]), "targets")
    src = load_or_download(base, s["SOURCE_PATH"], s["SOURCE_WFS_URL"], s["SOURCE_WFS_LAYER"],
                           s["SOURCE_CACHE"], "sources", s["CRS"])
    tr_src = QgsCoordinateTransform(src.crs(), crs, QgsProject.instance())
    tr_tgt = QgsCoordinateTransform(tgt.crs(), crs, QgsProject.instance())
    missing = set(float(m) for m in s["MISSING_VALUES"])

    log("Reading transfer rules ...")
    rules = read_rules(resolve(base, s["RULES_CSV"]), src.fields())
    needed = sorted(set(list(rules) + [wf for r, wf in rules.values() if r == "weighted_mean"]))

    # source polygons: geometry, full area and the needed values
    sources, index = {}, QgsSpatialIndex()
    for f in src.getFeatures():
        g = QgsGeometry(f.geometry())
        if g.isEmpty():
            continue
        g.transform(tr_src)
        g = valid_geometry(g)
        a = g.area()
        if a <= 0:
            continue
        sources[f.id()] = {"geom": g, "area": a, "vals": {n: value(f[n], missing) for n in needed}}
        sf = QgsFeature(f.id())
        sf.setGeometry(g)
        index.addFeature(sf)
    log(f"Source polygons: {len(sources)}")

    # overlay: allocation weights w_ij
    targets, pairs, coverage = [], [], {}
    for t in tgt.getFeatures():
        g = QgsGeometry(t.geometry())
        g.transform(tr_tgt)
        g = valid_geometry(g)
        k = len(targets)
        targets.append(t)
        for j in index.intersects(g.boundingBox()):
            inter = g.intersection(sources[j]["geom"])
            a = inter.area() if not inter.isEmpty() else 0.0
            if a > s["SLIVER_AREA"]:
                w = a / sources[j]["area"]
                pairs.append((k, j, w))
                coverage[j] = coverage.get(j, 0.0) + w
    log(f"Target polygons: {len(targets)}; source-target pairs: {len(pairs)}")

    worst = max(coverage.values(), default=0.0)
    if worst > 1 + s["COVERAGE_TOLERANCE"]:
        bad = [j for j, c in coverage.items() if c > 1 + s["COVERAGE_TOLERANCE"]]
        raise RuntimeError(f"Coverage exceeds 1 for {len(bad)} source polygons (max {worst:.6f}); "
                           "target polygons overlap. Nothing was written.")

    # aggregation
    num = [{} for _ in targets]
    den = [{} for _ in targets]
    for k, j, w in pairs:
        vals = sources[j]["vals"]
        for field, (rule, wf) in rules.items():
            x = vals[field]
            if x is None:
                continue
            if rule == "sum":
                num[k][field] = num[k].get(field, 0.0) + x * w
            else:
                n = vals[wf]
                if n is None or n <= 0:
                    continue
                num[k][field] = num[k].get(field, 0.0) + x * n * w
                den[k][field] = den[k].get(field, 0.0) + n * w

    # output
    fields = QgsFields(tgt.fields())
    for field in rules:
        name = s["FIELD_PREFIX"] + field
        if fields.indexOf(name) >= 0:
            raise RuntimeError(f"Output field '{name}' already exists in the target layer; "
                               "set FIELD_PREFIX.")
        fields.append(QgsField(name, QVariant.Double))
    out_path = resolve(base, s["OUTPUT_GPKG"])
    os.makedirs(os.path.dirname(out_path), exist_ok=True)
    opts = QgsVectorFileWriter.SaveVectorOptions()
    opts.driverName = "GPKG"
    opts.layerName = s["OUTPUT_LAYER"]
    opts.actionOnExistingFile = (QgsVectorFileWriter.CreateOrOverwriteLayer
                                 if os.path.exists(out_path) else QgsVectorFileWriter.CreateOrOverwriteFile)
    writer = QgsVectorFileWriter.create(out_path, fields, QgsWkbTypes.MultiPolygon, crs,
                                        QgsProject.instance().transformContext(), opts)
    n_in = tgt.fields().count()
    for k, t in enumerate(targets):
        out = QgsFeature(fields)
        g = QgsGeometry(t.geometry())
        g.transform(tr_tgt)
        g.convertToMultiType()
        out.setGeometry(g)
        attrs = list(t.attributes())
        for field, (rule, wf) in rules.items():
            if field not in num[k]:
                attrs.append(None)
            elif rule == "sum":
                attrs.append(num[k][field])
            else:
                d = den[k].get(field, 0.0)
                attrs.append(num[k][field] / d if d > 0 else None)
        out.setAttributes(attrs[:n_in] + attrs[n_in:])
        writer.addFeature(out)
    del writer

    # checks reported in the console (not stored as attributes)
    full = sum(1 for c in coverage.values() if c >= 1 - s["COVERAGE_TOLERANCE"])
    part = sum(1 for c in coverage.values() if c < 1 - s["COVERAGE_TOLERANCE"])
    none = len(sources) - len(coverage)
    log("--- Checks ---")
    log(f"Maximum coverage c_j: {worst:.9f} (limit 1 + {s['COVERAGE_TOLERANCE']})")
    log(f"Source polygons fully / partly / not covered: {full} / {part} / {none}")
    log("Extensive variables: source total | allocated total | allocated / source")
    for field, (rule, _) in rules.items():
        if rule != "sum":
            continue
        tot = sum(v["vals"][field] for v in sources.values() if v["vals"][field] is not None)
        alloc = sum(n.get(field, 0.0) for n in num)
        share = alloc / tot if tot else float("nan")
        log(f"  {field}: {tot:,.1f} | {alloc:,.1f} | {share:.4f}")
    log(f"Output: {out_path} (layer '{s['OUTPUT_LAYER']}')")
    return out_path


if __name__ == "__main__":
    standalone = QgsApplication.instance() is None
    if standalone:
        qgs = QgsApplication([], False)
        qgs.initQgis()
    try:
        main()
    finally:
        if standalone:
            qgs.exitQgis()
elif __name__ == "__console__":
    main()
