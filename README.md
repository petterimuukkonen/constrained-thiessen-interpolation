# Municipality-constrained Thiessen polygons and areal interpolation (PyQGIS)

Two PyQGIS scripts that (1) build a proximity-based polygon for each point
location (e.g. a school) within its municipality and (2) transfer area-based
statistics (e.g. postal code area statistics) to those polygons with
variable-specific rules. The scripts accompany the article
*Muukkonen, P. Municipality-constrained Thiessen polygons and mass-preserving areal interpolation: Linking schools to area-based statistics*.

By default the scripts use Finnish open data: municipal boundaries and the
Paavo postal code dataset are downloaded from Statistics Finland's Web Feature
Services. The point layer is your own file. Any other boundary polygons,
source polygons and statistics can be used by changing the settings.

## Requirements

* QGIS 3.28 or later (tested with QGIS 3.34). No other packages are needed.
* The point layer, e.g. schools, as a GeoPackage, shapefile or other format
that QGIS can read, with a unique identifier field.

## Files

|File|Purpose|
|-|-|
|`scripts/01\_build\_zones.py`|Routine 1: eligible points, consolidation of points within 50 m, municipal membership, half-plane construction of the polygons, checks|
|`scripts/02\_transfer\_statistics.py`|Routine 2: overlay with source polygons, area weights, sums and weighted means, coverage and total checks|
|`rules/paavo\_2026.csv`|Transfer rules for the 104 analytical variables of the Paavo postal code dataset 2026|
|`data/`|Your input files and the local copies of downloaded data (not stored in the repository)|
|`output/`|Results (not stored in the repository)|

## Use

1. Copy your point file to `data/`.
2. Open `scripts/01\_build\_zones.py` in the QGIS Python console editor
(*Plugins > Python Console > Show Editor*) and edit the `SETTINGS` block:
`POINTS\_PATH`, `POINT\_ID\_FIELD` and `POINT\_FILTER` (for example
`"grades\_1\_6" = 1`). Run the script.
3. Open `scripts/02\_transfer\_statistics.py`, check `TARGET\_PATH` and
`OUTPUT\_GPKG`, and run it.
4. Repeat with another `POINT\_FILTER` and output names for a second network
(e.g. grades 7–9).

The scripts can also be run from a terminal with the Python interpreter of
a QGIS installation: `python3 scripts/01\_build\_zones.py`.

On the first run, the municipal boundaries and the Paavo postal code dataset
are downloaded and saved in `data/cache/`. Later runs use these local copies,
so results stay reproducible. Delete the cache files to download the data
again. To use your own files instead, set `BOUNDARY\_PATH` or `SOURCE\_PATH`.

## Settings for other data

* **Boundary polygons**: any polygon layer (regions, districts) with an
identifier field (`BOUNDARY\_PATH`, `BOUNDARY\_ID\_FIELD`, `BOUNDARY\_NAME\_FIELD`).
* **Source polygons and statistics**: any polygon layer with numeric fields
(`SOURCE\_PATH`) and a rules file (`RULES\_CSV`) with the columns
`field, rule, weight\_field, note`. The rules are:

  * `sum` – counts and additive totals, allocated in proportion to the
intersection area;
  * `weighted\_mean` – means and other intensive values, weighted by the
allocated base count given in `weight\_field`;
  * `ignore` – identifiers and metadata.
Fields without a rule are not transferred.
* **Coordinate reference system**: `CRS` must be a projected system in metres
(default EPSG:3067, ETRS89 / TM35FIN). Inputs in other systems are
reprojected.
* **Missing values**: null, non-finite values and codes listed in
`MISSING\_VALUES` (default −1) are excluded, not treated as zero.

## Interpretation

The polygons are proximity-based contextual zones, not admission areas or
catchments. The transferred values assume that each quantity is distributed
uniformly within its source polygon. Values transferred to the polygons with
`weighted\_mean` from source medians are weighted means of medians, not medians
of the pooled population. Where some source values are missing, a transferred
value can be a partial total. See the article for details.

## Data sources and licences

* Statistics Finland, Municipality-based statistical units (municipal
boundaries), WFS `https://geo.stat.fi/geoserver/tilastointialueet/wfs`, CC BY 4.0.
* Statistics Finland, Paavo – Open data by postal code area, WFS
`https://geo.stat.fi/geoserver/postialue/wfs`, CC BY 4.0.

Cite the data providers when you publish results. No data are distributed
with this repository.

## Licence

Code: MIT licence (see `LICENSE`).

