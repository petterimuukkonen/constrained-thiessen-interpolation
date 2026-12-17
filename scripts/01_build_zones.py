"""
Routine 1: municipality-constrained Thiessen polygons for point locations.

For every point (for example a school), the script builds the part of its
municipality that is no farther from the point than from any other eligible
point in the same municipality (Equation 1 in the article). Each polygon is
constructed by successive half-plane intersections.

Default data (Finland)
  * Municipal boundaries are downloaded from Statistics Finland's open Web
    Feature Service (WFS, CC BY 4.0) and cached locally on the first run.
  * The point layer is your own file (any format QGIS can read).
  Any other boundary polygons can be used by setting BOUNDARY_PATH.

Steps
  1. Read points and keep the eligible ones (optional QGIS filter expression).
  2. Consolidate points at identical coordinates or closer than MERGE_DISTANCE
     (connected components); one representative point is kept per group and
     the removed points are written to a log file.
  3. Assign each point to the first boundary polygon that contains it.
     Points outside all boundary polygons are reported, never moved.
  4. Build one polygon per point within its boundary polygon.
  5. Run computational checks and write a GeoPackage layer.

How to run
  * In QGIS: Plugins > Python Console > Show Editor > open this file >
    edit the SETTINGS block > Run Script.
  * From a terminal with a QGIS installation:  python3 01_build_zones.py

Relative paths are resolved against PROJECT_DIR. Apart from the optional WFS
download, the script reads and writes local files only. It stores no user
or login information.
License: MIT (see LICENSE).
"""

# =============================================================================
# SETTINGS - edit these for your own data
# =============================================================================
SETTINGS = {
    # Folder against which relative paths are resolved.
    # None = the repository root (the parent of the scripts folder).
    "PROJECT_DIR": None,

    # --- Point layer (e.g. schools): your own file -------------------------
    "POINTS_PATH": "data/schools.gpkg",       # e.g. "data/schools.shp"
    "POINT_ID_FIELD": "tunn",                 # unique identifier of each point
    # QGIS expression selecting eligible points; "" = all points.
    # Example: schools providing grades 1-6 in your own indicator field.
    "POINT_FILTER": "\"grades_1_6\" = 1",

    # --- Boundary polygons --------------------------------------------------
    # None = download municipal boundaries from Statistics Finland's WFS
    # (settings below). Otherwise a local file, e.g. "data/municipalities.gpkg".
    "BOUNDARY_PATH": None,
    "BOUNDARY_WFS_URL": "https://geo.stat.fi/geoserver/tilastointialueet/wfs",
    "BOUNDARY_WFS_LAYER": "tilastointialueet:kunta1000k_2026",
    "BOUNDARY_CACHE": "data/cache/municipalities_2026.gpkg",
    "BOUNDARY_ID_FIELD": "kunta",             # municipality code
    "BOUNDARY_NAME_FIELD": "nimi",            # "" if there is no name field

    # Coordinate reference system for all calculations (projected, metres).
    "CRS": "EPSG:3067",                       # ETRS89 / TM35FIN

    # --- Consolidation of nearby points ------------------------------------
    # Points within this distance (metres) are merged through connected
    # components. 0 = merge identical coordinates only.
    "MERGE_DISTANCE": 50.0,
    # Preference when choosing the representative point of a group: each item
    # is a QGIS expression, and a point matching an earlier expression is
    # preferred. Remaining ties are resolved by the smallest identifier.
    # Example for Statistics Finland's Educational institutions data:
    # ordinary comprehensive schools (oltyp = 11) before special schools.
    "REPRESENTATIVE_PRIORITY": [
        "\"oltyp\" = 11",
    ],

    # --- Output ------------------------------------------------------------
    "OUTPUT_GPKG": "output/school_polygons_1_6.gpkg",
    "OUTPUT_LAYER": "school_polygons",
    "OUTPUT_BOUNDARY_ID_FIELD": "muni_code",
    "OUTPUT_BOUNDARY_NAME_FIELD": "muni_name",
    "CONSOLIDATION_LOG_CSV": "output/school_polygons_1_6_removed_points.csv",

    # Half-plane length = HALF_PLANE_FACTOR x max(envelope width, height, MIN_EXTENT)
    "HALF_PLANE_FACTOR": 100.0,
    "MIN_EXTENT": 1000.0,
}
# =============================================================================

import csv
import math
import os
import sys

from qgis.core import (
    QgsApplication, QgsCoordinateTransform, QgsExpression, QgsExpressionContext,
    QgsExpressionContextUtils, QgsFeature, QgsFeatureRequest, QgsField, QgsFields,
    QgsGeometry, QgsPointXY, QgsProject, QgsSpatialIndex, QgsVectorFileWriter,
    QgsVectorLayer, QgsWkbTypes,
)
from qgis.PyQt.QtCore import QVariant


def log(msg):
    print(msg, flush=True)


def project_dir(settings):
    if settings["PROJECT_DIR"]:
        return os.path.abspath(settings["PROJECT_DIR"])
    try:
        return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    except NameError:  # QGIS console without __file__
        return os.getcwd()


def resolve(base, path):
    """Resolve 'file|layername=x' style paths against base."""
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


def to_crs(layer, crs_id):
    """Return the layer reprojected to crs_id (in memory) if needed."""
    from qgis.core import QgsCoordinateReferenceSystem
    target = QgsCoordinateReferenceSystem(crs_id)
    if layer.crs() == target:
        return layer
    tr = QgsCoordinateTransform(layer.crs(), target, QgsProject.instance())
    mem = QgsVectorLayer(f"{QgsWkbTypes.displayString(layer.wkbType())}?crs={crs_id}", layer.name(), "memory")
    mem.dataProvider().addAttributes(layer.fields())
    mem.updateFields()
    feats = []
    for f in layer.getFeatures():
        g = QgsGeometry(f.geometry())
        g.transform(tr)
        nf = QgsFeature(mem.fields())
        nf.setAttributes(f.attributes())
        nf.setGeometry(g)
        feats.append(nf)
    mem.dataProvider().addFeatures(feats)
    log(f"Reprojected '{layer.name()}' to {crs_id}")
    return mem


def check_projected(layer):
    crs = layer.crs()
    if crs.isGeographic():
        raise RuntimeError(
            f"Layer '{layer.name()}' uses a geographic CRS ({crs.authid()}). "
            "Distances and areas require a projected CRS in metres; reproject first.")


def expression_matcher(layer, expression):
    if not expression:
        return lambda f: True
    exp = QgsExpression(expression)
    if exp.hasParserError():
        raise RuntimeError(f"Invalid expression {expression!r}: {exp.parserErrorString()}")
    ctx = QgsExpressionContext()
    ctx.appendScopes(QgsExpressionContextUtils.globalProjectLayerScopes(layer))

    def match(feature):
        ctx.setFeature(feature)
        return bool(exp.evaluate(ctx))
    return match


# -----------------------------------------------------------------------------
# 1-2. Eligible points and consolidation
# -----------------------------------------------------------------------------
def read_points(layer, s):
    eligible = expression_matcher(layer, s["POINT_FILTER"])
    priorities = [expression_matcher(layer, e) for e in s["REPRESENTATIVE_PRIORITY"]]
    pts, seen = [], set()
    for f in layer.getFeatures():
        g = f.geometry()
        if g is None or g.isEmpty() or not eligible(f):
            continue
        if g.isMultipart():
            parts = g.asMultiPoint()
            if len(parts) != 1:
                raise RuntimeError(f"Feature {f[s['POINT_ID_FIELD']]} has {len(parts)} points.")
            xy = parts[0]
        else:
            xy = g.asPoint()
        pid = f[s["POINT_ID_FIELD"]]
        if pid in seen:
            raise RuntimeError(f"Duplicate identifier in POINT_ID_FIELD: {pid}")
        seen.add(pid)
        rank = next((k for k, m in enumerate(priorities) if m(f)), len(priorities))
        pts.append({"id": pid, "xy": QgsPointXY(xy), "feature": QgsFeature(f), "rank": rank})
    return pts


def id_key(v):
    """Sort numbers numerically and text alphabetically."""
    return (0, float(v), "") if isinstance(v, (int, float)) else (1, 0.0, str(v))


def consolidate(pts, distance):
    """Connected components of points within `distance`; keep one per group."""
    parent = list(range(len(pts)))

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    index = QgsSpatialIndex()
    for i, p in enumerate(pts):
        f = QgsFeature(i)
        f.setGeometry(QgsGeometry.fromPointXY(p["xy"]))
        index.addFeature(f)
    d = max(distance, 0.0)
    for i, p in enumerate(pts):
        box = QgsGeometry.fromPointXY(p["xy"]).boundingBox().buffered(d)
        for j in index.intersects(box):
            if j > i and p["xy"].distance(pts[j]["xy"]) <= d:
                parent[find(i)] = find(j)
    groups = {}
    for i in range(len(pts)):
        groups.setdefault(find(i), []).append(i)
    kept, removed = [], []
    for members in groups.values():
        members.sort(key=lambda k: (pts[k]["rank"], id_key(pts[k]["id"])))
        keep = members[0]
        kept.append(pts[keep])
        for k in members[1:]:
            removed.append((pts[k], pts[keep], pts[k]["xy"].distance(pts[keep]["xy"])))
    kept.sort(key=lambda p: id_key(p["id"]))
    return kept, removed


# -----------------------------------------------------------------------------
# 3-4. Boundary membership and half-plane construction
# -----------------------------------------------------------------------------
def half_plane(focal, other, length):
    """Polygon covering the side of the perpendicular bisector that contains `focal`."""
    mx, my = (focal.x() + other.x()) / 2.0, (focal.y() + other.y()) / 2.0
    dx, dy = other.x() - focal.x(), other.y() - focal.y()
    n = math.hypot(dx, dy)
    dx, dy = dx / n, dy / n          # unit vector towards the competitor
    nx, ny = -dy, dx                 # unit vector along the bisector
    ring = [QgsPointXY(mx + length * nx, my + length * ny),
            QgsPointXY(mx - length * nx, my - length * ny),
            QgsPointXY(mx - length * nx - length * dx, my - length * ny - length * dy),
            QgsPointXY(mx + length * nx - length * dx, my + length * ny - length * dy)]
    ring.append(ring[0])
    return QgsGeometry.fromPolygonXY([ring])


def build_cells(boundary_geom, points, s):
    env = boundary_geom.boundingBox()
    length = s["HALF_PLANE_FACTOR"] * max(env.width(), env.height(), s["MIN_EXTENT"])
    cells = {}
    for p in points:
        cell = QgsGeometry(boundary_geom)
        others = sorted((q for q in points if q is not p),
                        key=lambda q: p["xy"].sqrDist(q["xy"]))
        for q in others:
            if p["xy"].sqrDist(q["xy"]) == 0:
                continue  # identical coordinates are removed by consolidation
            cell = cell.intersection(half_plane(p["xy"], q["xy"], length))
            if cell.isEmpty():
                break
        cells[p["id"]] = cell
    return cells


def main(s=SETTINGS):
    base = project_dir(s)
    pts_layer = to_crs(load_layer(resolve(base, s["POINTS_PATH"]), "points"), s["CRS"])
    bnd_layer = to_crs(load_or_download(base, s["BOUNDARY_PATH"], s["BOUNDARY_WFS_URL"],
                                        s["BOUNDARY_WFS_LAYER"], s["BOUNDARY_CACHE"], "boundaries", s["CRS"]), s["CRS"])
    check_projected(bnd_layer)

    pts = read_points(pts_layer, s)
    log(f"Eligible points: {len(pts)}")
    pts, removed = consolidate(pts, s["MERGE_DISTANCE"])
    log(f"Consolidation: {len(removed)} points removed, {len(pts)} representative points kept")

    # boundary membership: first containing polygon in feature order
    boundaries = [f for f in bnd_layer.getFeatures()]
    index = QgsSpatialIndex(bnd_layer.getFeatures())
    order = {f.id(): k for k, f in enumerate(boundaries)}
    by_id = {f.id(): f for f in boundaries}
    members, unassigned = {}, []
    for p in pts:
        g = QgsGeometry.fromPointXY(p["xy"])
        cand = sorted(index.intersects(g.boundingBox()), key=order.get)
        hit = next((c for c in cand if by_id[c].geometry().intersects(g)), None)
        if hit is None:
            unassigned.append(p)
        else:
            members.setdefault(hit, []).append(p)
    log(f"Points outside all boundary polygons (not assigned): {len(unassigned)}")

    # output fields: point attributes + boundary id/name
    fields = QgsFields(pts_layer.fields())
    for fld in [s["OUTPUT_BOUNDARY_ID_FIELD"], s["OUTPUT_BOUNDARY_NAME_FIELD"]]:
        if fields.indexOf(fld) >= 0:
            raise RuntimeError(f"Output field '{fld}' already exists in the point layer.")
    bid_type = bnd_layer.fields().field(s["BOUNDARY_ID_FIELD"]).type()
    fields.append(QgsField(s["OUTPUT_BOUNDARY_ID_FIELD"], bid_type))
    fields.append(QgsField(s["OUTPUT_BOUNDARY_NAME_FIELD"], QVariant.String))

    out_path = resolve(base, s["OUTPUT_GPKG"])
    os.makedirs(os.path.dirname(out_path), exist_ok=True)
    opts = QgsVectorFileWriter.SaveVectorOptions()
    opts.driverName = "GPKG"
    opts.layerName = s["OUTPUT_LAYER"]
    opts.actionOnExistingFile = (QgsVectorFileWriter.CreateOrOverwriteLayer
                                 if os.path.exists(out_path) else QgsVectorFileWriter.CreateOrOverwriteFile)
    writer = QgsVectorFileWriter.create(out_path, fields, QgsWkbTypes.MultiPolygon, bnd_layer.crs(),
                                        QgsProject.instance().transformContext(), opts)

    n_cells, problems, without_cell = 0, [], []
    for fid in sorted(members, key=order.get):
        b = by_id[fid]
        group = members[fid]
        cells = build_cells(b.geometry(), group, s)
        if len(cells) != len(group):
            problems.append(f"{b[s['BOUNDARY_ID_FIELD']]}: {len(cells)} cells for {len(group)} points")
        for p in group:
            cell = cells.get(p["id"])
            if cell is None or cell.isEmpty():
                without_cell.append(p["id"])
                continue
            if not cell.intersects(QgsGeometry.fromPointXY(p["xy"])):
                problems.append(f"point {p['id']} is not inside its own cell")
            cell.convertToMultiType()
            out = QgsFeature(fields)
            out.setGeometry(cell)
            for k, v in enumerate(p["feature"].attributes()):
                out.setAttribute(k, v)
            out.setAttribute(s["OUTPUT_BOUNDARY_ID_FIELD"], b[s["BOUNDARY_ID_FIELD"]])
            out.setAttribute(s["OUTPUT_BOUNDARY_NAME_FIELD"],
                             str(b[s["BOUNDARY_NAME_FIELD"]]) if s["BOUNDARY_NAME_FIELD"] else None)
            writer.addFeature(out)
            n_cells += 1
    del writer

    # consolidation log (identifiers, names and coordinates of public point records)
    if s["CONSOLIDATION_LOG_CSV"]:
        log_path = resolve(base, s["CONSOLIDATION_LOG_CSV"])
        with open(log_path, "w", newline="", encoding="utf-8") as fh:
            w = csv.writer(fh)
            w.writerow(["removed_id", "retained_id", "distance", "x", "y"])
            for r, k, dist in removed:
                w.writerow([r["id"], k["id"], f"{dist:.2f}", r["xy"].x(), r["xy"].y()])

    log("--- Checks ---")
    log(f"Zones written: {n_cells}")
    log(f"Assigned points without a zone: {len(without_cell)} {without_cell[:10]}")
    log(f"Unassigned point identifiers: {[p['id'] for p in unassigned][:20]}")
    log(f"Problems: {len(problems)}")
    for msg in problems[:20]:
        log("  " + msg)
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
elif __name__ == "__console__":   # QGIS Python console
    main()
