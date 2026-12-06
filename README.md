# POSIM-Terrain

[한국어](README.ko.md)

> This project is developed with assistance from large language models (LLMs).

Generate land and ocean terrain from latitude and longitude. POSIM-Terrain exports one numeric field for meshes, collision checks and sensor geometry. WWW-POSIM uses this library for its geographic worlds.

## Install

Python 3.10 or later is required.

```sh
git clone https://github.com/IOES-Lab/POSIM-Terrain.git
cd POSIM-Terrain
python -m venv .venv
. .venv/bin/activate
python -m pip install -e .
```

On Windows, activate `.venv\Scripts\activate` instead.

## Generate a region

```sh
python -m posim_terrain --spec examples/busan.json --output out/busan
```

This exports a terrain mesh and SDF using numeric sources. To include the installed POSIM ocean world and run Gazebo's SDF check, add `--engine-world` in a configured POSIM/ROS environment.

For a satellite-textured export, prepare the Sentinel-2 cache first, then generate the region:

```sh
python -m posim_terrain.coastal_detail --spec examples/busan.json
python -m posim_terrain --spec examples/busan.json --output out/busan
```

The cache command downloads clear Sentinel-2 RGB imagery and OSM coastline cells for the region. `manifest.json` records the texture status. Texture preparation preserves the numeric elevation field.
Complete regional cells with current imagery and matching checksums are reused without downloading or extracting the global coastline archive. Missing, outdated or damaged cells are refreshed.
Source identity includes the coastal data for the requested region. Refreshing another region preserves that identity.

```python
from posim_terrain.terrain import build

build({"latitude": 35.09, "longitude": 129.055,
       "width_m": 20000, "height_m": 20000, "samples": 257,
       "source_policy": "auto"}, "out/busan",
      engine_world=False, validate_sdf=False)
```

- Latitude: −75° to +75°
- Region width and height: 1–20 km
- Samples per axis: 33, 65, 129 or 257
- Local axes: x east, y north, z up; metres
- Sea level: 0 m
- Data cache: `~/.cache/posim-terrain`; set `POSIM_TERRAIN_DATA_DIR` to select another directory

`auto` combines available bathymetry with Copernicus GLO-30 land. `gebco` uses only GEBCO. Provider URLs, hashes, coverage, quality and vertical datum assumptions are recorded. Missing numeric coverage fails generation.

GEBCO subset lookup uses a SQLite metadata index. File size and modification time identify changed sidecars; selected subsets retain the source URL, raw SHA-256 and coordinate-axis checks. The derived index can be rebuilt or replaced by the verified scan when unavailable. It stores no elevation samples or data approvals.

### Local GEBCO 2026 coverage

For operation during a CEDA outage, build an optional elevation database from verified 90° × 90° [GEBCO 2026](https://www.gebco.net/data-products/gridded-bathymetry-data) ice surface NetCDF tiles. For interrupted transfers, replace any 90° tile with nine 30° × 30° tiles. The builder rejects gaps and overlaps. Use a trusted acquisition manifest and keep it with the original files. The builder needs about 8 GB of free space in addition to the originals and any existing database.

```sh
python -m posim_terrain.gebco_global "$VALIDATED" "$ASSETS/providers/gebco-global-2026"
```

`VALIDATED` contains the tiles and `manifest.json`. The [builder](src/posim_terrain/gebco_global.py) checks the release, grid registration, tile bounds, file names, elevations, axes and source hashes before replacing `elevation.sqlite`. Set `ASSETS` to the terrain worker’s active data directory. Each request checks the blocks it reads. If a block is missing or invalid, the whole request uses the usual subset cache and download path. Other providers may still require network access. GEBCO data are for simulation here and must not be used for real navigation.

## Output and structure

| Path | Contents |
|---|---|
| `src/posim_terrain/terrain.py` | Geographic projection, numeric sampling and export |
| `terrain_sources.py`, `bathymetry.py` | Source selection, bounded downloads and coverage |
| `coastal_detail.py`, `seabed_visual.py` | Optional OSM/Sentinel refinement and visual textures |
| `floating_origin.py` | Rigid geographic frames |
| `canal_override.py`, `data/` | Bounded Suez simulation geometry |
| `examples/` | New York, Busan and Tokyo specifications and terrain bundles |
| `tests/` | Source, shoreline, date-line and frame checks |

Each generated directory contains `projected.npz`, `terrain.json`, `terrain.dae`, `world.sdf`, `manifest.json` and `source-providers.json`. Mesh interpolation does not improve source measurement accuracy. Copernicus land uses an explicit EGM2008-to-MSL approximation. Suez water uses a labelled 10 m simulation depth assumption. These artifacts support simulation; they are not certified navigation charts.

See [city terrain examples](examples/README.md) and [source notices](NOTICE.md).

## Tests

```sh
python -m unittest discover -s tests
```

Code: [Apache-2.0](LICENSE). Datasets retain their own terms and attribution.

## Seabed appearance

Seabed visuals use the packaged 2K diffuse, OpenGL normal and roughness maps from [Aerial Beach 01 by Rob Tuytel](https://polyhaven.com/a/aerial_beach_01), licensed [CC0](https://polyhaven.com/license). The texture repeats every 30 m and contains no baked grid. Asset URLs and SHA-256 hashes are recorded in `src/posim_terrain/assets/seabed/manifest.json`. Runtime texture use requires no network access. The imagery represents generic sand; numeric bathymetry defines the actual terrain.
