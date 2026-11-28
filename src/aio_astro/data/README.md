# Offline chart data

The datasets in this directory are distributed under their upstream terms,
separately from the GPL-3.0-or-later application source. No runtime download is
required. `manifest.json` records the SHA-256 of every staged source file and the
output catalog counts (`stars`, `deep_sky` including the addendum, and `addendum`).

## HYG v4.1

119,625 fixed stars, excluding Sol. Credit: David Nash / Astronexus and HYG
contributors. Source: [HYG database archive](https://github.com/astronexus/HYG-Database/tree/c7f7f883fe678cc7680169a50ccd7dcc49b060ce/hyg).
License: **CC BY-SA 4.0**; the full terms are included in `CC-BY-SA-4.0.txt`.

Source file: `hyg/CURRENT/hygdata_v41.csv` at commit
`c7f7f883fe678cc7680169a50ccd7dcc49b060ce`. Selected fields were converted into
`catalog.json.gz`: identifiers, names and aliases, ICRS/J2000 positions, magnitude,
B−V index, proper motions and the HYG `con` constellation abbreviation. No synthetic
stars were added and stars carry no angular size. Runtime chart
positions include first-order tangential proper motion from epoch J2000, without
radial perspective or individual distance corrections.

## OpenNGC

13,309 NGC/IC entries with coordinates, excluding duplicates and nonexistent
entries. This includes galaxies, nebulae, clusters and historically catalogued
stellar objects. Credit: Mattia Verga and OpenNGC contributors. Source:
[OpenNGC](https://github.com/mattiaverga/OpenNGC/tree/be3cd6c5498806a2fbb2f7e0452ef802dbb02be0).
License: **CC BY-SA 4.0**, included here. Source file: `database_files/NGC.csv`.
Fields were selected and converted from sexagesimal coordinates; identifiers,
Messier numbers and common names are searchable aliases. Missing magnitudes remain
unknown, rather than being invented. HYG and OpenNGC's adapted combined catalog
remains CC BY-SA 4.0.

Since 0.8.0 the catalog also includes the 63 usable objects from OpenNGC's
`database_files/addendum.csv` at the same commit (notable objects outside NGC/IC:
Melotte, Caldwell, Barnard, `Cl` and `H` clusters, Hickson compact groups,
PGC/UGC/ESO galaxies and MWSC clusters; the one `Dup` row is skipped). Their
display names split the catalogue prefix from the number and drop leading zeros
(`Mel022` → `Mel 22`, `ESO056-115` → `ESO 56-115`); the raw OpenNGC name stays the
identifier. `C` rows are Caldwell objects and also get a `Caldwell n` alias, `B`
rows `Barnard n` and `Mel` rows `Melotte n`. Messier numbers give the same
`M45 · Mel 22 · Pleiades` style as NGC/IC rows.

Deep-sky rows also keep these OpenNGC fields as published (see upstream
`NGC_guide.txt`), with blanks left unknown:

- `MajAx` / `MinAx`: apparent major and minor axes in arcmin;
- `PosAng`: major-axis position angle in degrees, north through east;
- `SurfBr`: mean surface brightness within the 25 mag/arcsec² isophote (B band),
  in mag/arcsec², galaxies only;
- `Const`: constellation abbreviation (OpenNGC writes Serpens Caput/Cauda as
  `Se1`/`Se2`).

OpenNGC type codes are shown as readable kinds (for example `GPair` → Galaxy pair,
`*` → Catalogued star, `*Ass` → Asterism, `DrkN` → Dark nebula); `Star` is reserved
for HYG rows.

OpenNGC acknowledges NED (NASA/IPAC Extragalactic Database, operated by JPL/Caltech
under contract with NASA), HyperLEDA, SIMBAD/CDS Strasbourg, HEASARC, and Harold
Corwin's NGC/IC positions and notes. See its upstream README and source records for
the complete data-source credits and field provenance.

## Milky Way and constellations

Source: [d3-celestial](https://github.com/ofrohn/d3-celestial/tree/7e720a3de062059d4c5400a379146a601d9010e0/data),
commit `7e720a3de062059d4c5400a379146a601d9010e0`. Copyright © 2015 Olaf Frohn;
the upstream BSD-3-Clause notice is retained in `d3-celestial-LICENSE.txt`.

- `milky_way.json.gz`: five J2000 brightness-outline layers from `mw.json`.
  Original outline catalog: **José R. Vieira**, Milky Way Outline Catalog,
  converted to GeoJSON by Olaf Frohn. `milky_way_texture.json.gz` is an adapted
  0.25-degree raster made by scan-converting those polygons with wrap and hole
  handling. It is an outline-based visual layer, not photographic survey data
  or calibrated surface-brightness measurements.
- `constellations.json.gz`: upstream `constellations.lines.json`.
- `constellation_names.json.gz`: upstream `constellations.json` (IAU names and
  positions/line modifications from the d3-celestial project).
- `constellation_bounds.json.gz`: upstream `constellations.bounds.json`, unchanged
  apart from compact re-serialisation. d3-celestial credits the boundary data to
  the *Catalogue of Constellation Boundary Data*, Davenhall A.C., Leggett S.K.
  (1989). At runtime each edge shared by two constellations is drawn once and
  edges are densified to ≤ 1° steps along RA/Dec.

## Spacecraft trajectories (JPL Horizons)

`spacecraft.json.gz` holds trajectories for 19 deep-space probes: Voyager 1 and 2, New
Horizons, Pioneer 10 and 11, JWST, Euclid, Gaia, Europa Clipper, JUICE, Lucy, Psyche,
Juno, Parker Solar Probe, Solar Orbiter, BepiColombo, OSIRIS-APEX (formerly OSIRIS-REx),
Hera and Hayabusa2. Credit: **NASA/JPL Horizons On-Line Ephemeris System**, Solar System
Dynamics Group, Jet Propulsion Laboratory/Caltech
([API documentation](https://ssd-api.jpl.nasa.gov/doc/horizons.html)). Each probe's
Horizons trajectory source label (for example `Voyager_1_ST+refit2022_m`) is kept with its
data and shown in the app. The underlying trajectories come from the mission navigation
teams (NASA, ESA and JAXA) through Horizons.

States were fetched on 2026-11-21 as geometric geocentric (Horizons centre `500@399`) ICRF
position and velocity vectors in TDB, km and km/s, for 2020-01-01 to 2040-01-01 or the
shorter span Horizons covers for each mission. The build sampled each span every 12 h and
re-sampled flybys, perijoves, perihelia and manoeuvres at 30 min, 5 min, 1 min and 10 s
spacing. It then kept only the nodes that cubic Hermite interpolation needs to reproduce
every fetched state within 0.1″ as seen from Earth (or 5 m). The largest error found
against Horizons is recorded for each probe. No state is extrapolated beyond the
fetched span: a probe disappears from the app when its data ends. Horizons positions for
untracked probes (both Pioneers) and for future dates are predictions, with their own
uncertainty (for example ±1.7″ for Voyager 1 in 2030, as stated by Horizons). No
brightness or magnitude is included.

Rebuild (network access to `ssd.jpl.nasa.gov` through `curl`; raw replies are cached in
the staging directory, so a rebuild from the same replies is byte-identical):

```sh
uv run python scripts/build_spacecraft_data.py /path/to/staging src/aio_astro/data
```

## Moon and planet positions (JPL Horizons)

`major_bodies.json.gz` holds the Moon, the eight planets and the Earth from 2000-01-01 to at
least 2050-01-01 (states were fetched into mid-2051 so that every table's whole segments
reach 2050).
Credit: **NASA/JPL Horizons On-Line Ephemeris System**, Solar System Dynamics Group, Jet
Propulsion Laboratory/Caltech; each body's Horizons source label (DE441 for the Moon,
Mercury and Venus, the planetary-satellite solutions such as `jup365_merged` for planets with moons) is
kept with its data and shown in the app.

States were fetched on 2026-11-28 as geometric ICRF position and velocity vectors in TDB:
the planets' body centres (Horizons 199 to 899, not the system barycentres) relative to the
Solar-System barycentre (`500@0`), and the Moon (301) relative to the geocentre (`500@399`),
every 4 h (Moon), 12 h (Mercury, Jupiter), 1 day (Venus, Mars, Saturn) or 2 days (Uranus,
Neptune). They are fitted exactly like the planetary moons below (reference circle plus
Chebyshev departures over equal segments, 0.1″ tolerance at the body's closest distance
from Earth, integer quantisation) and every candidate is checked against all fetched states
and an independent 997-minute Horizons grid; the largest error (at most 0.15″) is recorded.
The Earth (399, every 4 h) is there only as a correction: Astropy's offline barycentric
Earth is about 100 km from Horizons', enough to move Mars by 0.2″. The app shifts each planet
by Astropy's Earth minus the bundled Earth at the observation instant and adds the Moon's
geocentric position to Astropy's Earth, so Astropy's Earth cancels when it forms the apparent
position. Outside the span, positions come from Astropy's built-in ephemeris and the app says
so.

```sh
uv run python scripts/build_major_body_data.py /path/to/staging src/aio_astro/data
```

## Planetary moons (JPL Horizons)

`satellites.json.gz` holds 20 moons: Phobos and Deimos; Io, Europa, Ganymede and Callisto;
Mimas, Enceladus, Tethys, Dione, Rhea, Titan, Hyperion and Iapetus; Ariel, Umbriel,
Titania, Oberon and Miranda; and Triton. Credit: **NASA/JPL Horizons On-Line Ephemeris
System**, Solar System Dynamics Group, Jet Propulsion Laboratory/Caltech. Each moon's
Horizons satellite-ephemeris label (for example `jup365_merged`), its mean radius and its
`V(1,0)` magnitude are taken from the Horizons reply and kept with its data.

States were fetched on 2026-11-21 as geometric ICRF position and velocity vectors relative
to the parent planet's body centre (Horizons `500@499`, `500@599`, `500@699`, `500@799`,
`500@899`) in TDB, every twelfth of an orbit, for 2020-01-01 to 2036-01-01. For each moon the
build fits a reference circle (mean orbital plane, mean radius, uniform phase) and stores its
radial, along-track and normal departures from that circle as Chebyshev polynomials over
equal segments, quantised to integers of 1/40 of the moon's tightest tolerance. The
tolerance is 0.1″ as seen from Earth at the planet's closest distance in each segment. Every
fit is checked against all fetched states and against a second Horizons fetch on an
unrelated 997-minute grid, and the largest error (at most 0.15″) is recorded for each moon.
Nothing is extrapolated outside the fitted span.

```sh
uv run python scripts/build_satellite_data.py /path/to/staging src/aio_astro/data
```

## Lunar feature names (IAU/USGS Gazetteer)

`lunar_features.json.gz` lists 839 named lunar features: the maria and similar plains,
near-side and limb craters at least 20 km across, the larger mountains, valleys, scarps,
capes, ridges and crater chains (at least 40 km), and the named stations. Source: the
**Gazetteer of Planetary Nomenclature**, IAU Working Group for Planetary System
Nomenclature and USGS Astrogeology Science Center
([GIS downloads](https://planetarynames.wr.usgs.gov/GIS_Downloads)), exported
`MOON_nomenclature_center_pts.zip` on 2026-11-21. It is a work of the US Government and in
the public domain. Kept per feature: IAU-approved name, feature-type code, centre latitude,
east longitude and diameter.

```sh
uv run python scripts/build_lunar_features.py MOON_nomenclature_center_pts.zip src/aio_astro/data
```

## Rings, rotation models and the Great Red Spot

These are numbers in the code, not data files. Ring radii are from the NASA NSSDCA
planetary ring fact sheets (Saturn, Jupiter, Uranus and Neptune). Poles and prime meridians
use the IAU WGCCRE recommendations (Archinal et al. 2011 and 2018). The default Great Red
Spot position (System II 79° on 2025-12-01, drifting +0.8° per 30 days) is from the British
Astronomical Association Jupiter Section, *Jupiter in 2025/26, Report no. 4* (J. Rogers,
2025-12-31, with data from the JUPOS team and ALPO-Japan); users can enter a newer one.
The Mars perennial polar cap outlines are approximate sizes (north about 1,100 km across,
south about 400 km, centred 87°S 315°E) for illustration.

## Computed lines

The ecliptic and galactic-equator layers are computed in the app, not bundled:
the J2000 mean ecliptic uses the IAU 2006 obliquity ε = 23.4392911° and 1° steps
in ecliptic longitude; the galactic equator (b = 0°) is transformed from
Astropy's Galactic frame to ICRS in 1° steps of galactic longitude.

The app inverse-projects the Milky Way layer for the requested time and location.
This avoids false polygon edges when a contour crosses the horizon or RA seam.

## Rebuilding

Stage the seven original files under the following names: `hyg.csv`, `ngc.csv`,
`addendum.csv` (OpenNGC `database_files/addendum.csv`), `mw.json`, `lines.json`,
`constellations.json`, and `bounds.json` (d3-celestial
`data/constellations.bounds.json`). Verify their SHA-256 hashes
against `manifest.json`, then run from the repository:

```sh
uv run python scripts/build_sky_data.py /path/to/source-files src/aio_astro/data
```

The script selects catalog fields, converts coordinates, rasterizes the overlay,
and writes deterministic compressed datasets (compact JSON, gzip mtime 0); rebuilding
from the same sources is byte-identical. Keep these credits and license texts
with the assets in source distributions and application bundles.
