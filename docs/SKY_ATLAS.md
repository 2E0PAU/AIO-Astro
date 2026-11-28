# Sky atlas

The **Sky atlas** tab (0.8.0) combines an interactive star atlas with saved observing
sites, a ranked list of tonight's best targets and field-of-view frames for your optical
trains. Everything here is for planning. Selecting, centring or framing something never
moves the telescope. Slews and syncs are separate, explicit menu actions, and they always
recompute positions at the actual current UTC for the mount's own reported site.

## Layout

- **Sidebar** (drag the divider to resize):
  - **Search**: find stars, deep-sky objects and the Sun, Moon and planets by name or
    catalog number (M31, NGC 7000, Vega, HIP 91262, Jupiter…). The details card shows the
    identity, catalogued magnitude, size and position angle, constellation, RA/Dec in
    sexagesimal and decimal degrees, altitude/azimuth at the chart time, and tonight's
    altitude curve with rise, transit/highest point and set in the site's local time.
    **Use as planned capture target** copies the target to Capture as FITS metadata.
  - **Tonight**: tonight's best targets for the site and (optionally) an optical train,
    grouped into *Solar system* and *Deep sky* categories (see below). The sidebar widens
    while this tab is shown, as far as the window allows.
  - **Site**: saved observing sites, manual entry or **Read from mount**.
  - **Frames**: optical trains whose sensor frames are drawn on the chart.
- **Toolbar**: frame (*Horizon* alt-az or *Equatorial* RA/Dec), projection
  (*Equidistant* or *Stereographic*), **Layers**, the faintest star magnitude drawn
  (★ ≤), **Reset** (whole sky at the zenith), **Centre** (the selection) and **Zoom to
  frame**.
- **Time bar**: **Live** follows the current UTC and refreshes every 30 s; otherwise the
  chart shows the UTC date/time in the box. **−1 h**, **−10 m**, **+10 m** and **+1 h** step
  the chart time (leaving live mode); **Now** returns to live. The site's local time is
  shown beside the buttons.
- **Status line**: RA/Dec and Alt/Az under the cursor and the object under the cursor.

### Chart controls

| Action | Mouse / keyboard |
| --- | --- |
| Pan (the sky follows the cursor) | Left-drag, or arrow keys |
| Zoom about the cursor | Wheel or trackpad pinch; **+** / **−** zoom about the centre |
| Centre and zoom ×2 (Shift: ×0.5) | Double-click an object or an empty point |
| Reset to the whole sky | **0** or **Home** |
| Centre the selection | **C** |
| Object menu (slew, sync, plan, centre) | Right-click an object |
| Chart-position menu | Right-click empty sky |

Hovering shows a card with the object's kind, magnitude, size, alt/az and RA/Dec.

### Views and projections

Both frames share one convention: the chart is drawn as the sky is seen from below, so
east is left of north (or of the zenith). In the **Horizon** frame the centre is an
azimuth/altitude; the default view is the zenith with north up, which matches the 0.7
chart exactly. In the **Equatorial** frame north is up and east left, with the centre at an
RA/Dec. Switching frames keeps the same sky point centred.
**Equidistant** keeps angular distance from the centre to scale and can show the whole
sphere; **stereographic** preserves shapes and is drawn to 160° from the centre.

### Layers

Milky Way, constellation lines and boundaries, labels, deep-sky objects, Sun/Moon/planets,
planetary moons, planet and lunar detail, spacecraft, the equatorial grid (RA hours, Dec degrees), the alt/az grid, the ecliptic, the galactic
equator (off by default), the ground, objects below the horizon and FOV frames. Deep-sky
objects use conventional atlas symbols; galaxies and nebulae larger than the symbol are
drawn at their catalogued size and position angle. Stars are sized by magnitude with a
slight colour tint from B−V. The Moon shows its phase and bright limb. Fainter stars and
labels appear progressively as you zoom; the ★ ≤ control caps the star magnitude.

## Observing sites

A site has a name, latitude (north +), longitude (**east +**), elevation (m), an IANA time
zone and a planning horizon limit (0–60°). Sites are saved in
`~/Library/Application Support/AIO Astro/sites.json` (versioned JSON, written atomically;
a damaged or newer-version file is never overwritten, and the error names the file). The
saved default (★) is applied at start-up. `AIO_ASTRO_CONFIG_DIR` relocates every saved
file, which the tests use.

**Read from mount** copies the connected mount's reported latitude/longitude/elevation into
the fields with its provenance: the mount name, the time it was read (UTC) and whether the
elevation came from the mount or from the configured fallback (Seestar reports Alpaca error
1024 for elevation; only that error permits the fallback). Nothing is saved until you press
**Save site**, and a reading you edit records the elevation as *manual*. On connection the
chart adopts the mount's site unless a saved site is shown, in which case the log says
so. **Use mount site** in Mount control copies it explicitly.

Saved sites only set the chart and planning location. Mount commands always use the
mount's own site.

## Tonight's best targets

Choose the evening (the local date on which the night begins; **Tonight** picks the
current or next night), darkness (astronomical −18°, nautical −12°, civil −6°), minimum
altitude, equipment (any, or one optical train), magnitude limit, how many targets to keep
per category, and the categories. **Find best targets** runs the planner in a background
thread; a newer request supersedes an older one. The site's horizon limit raises the
minimum altitude when it is higher; changing it, the site or the zone (even while a plan is
being calculated) marks the shown plan as out of date until **Find best targets** is pressed
again. The ranked tree shows Rank, Target, Score, Max alt, Hours and Best (local) by
default; right-click its header to show Type, Mag, Size, Moon and Framing. The night summary
sits directly above the results.

Results are grouped into **Solar system** (Moon, Planets) and **Deep sky** (Galaxies,
Emission nebulae, Nebulae, Planetary nebulae, Supernova remnants, Open clusters, Globular
clusters). Categories come only from the bundled OpenNGC types; nothing is reclassified by
hand (OpenNGC types M8, M16, M17 and M20 only as "Neb", so they appear under *Nebulae*).
Selecting a row centres the object in the atlas and plots its altitude with the Sun's
twilight bands and the Moon. Double-click (or Enter) also moves the chart to the target's
best time. The right-click menu offers slew/sync, **Use as planned capture target** and
**Show in atlas at best time**.

### Candidates

Deep-sky objects of the selected categories brighter than the magnitude limit, plus every
Messier and Caldwell object of those categories whatever its magnitude, plus Mercury to
Neptune and the Moon. In the bundled data only the four addendum Caldwell objects (C 9,
C 14, C 41, C 99) carry Caldwell aliases; other Caldwell objects are NGC/IC rows included by
magnitude. Targets that never reach the minimum altitude in darkness, or stay above it for
less than 0.5 h, are dropped. Unknown magnitudes and sizes stay unknown.

### Scoring (0–100, deterministic)

Each component is listed in the row's tooltip.

| Component | Points | Rule |
| --- | --- | --- |
| Visibility | 0–35 | 35 · min(1, hours above minimum in darkness / min(dark hours, 6)) |
| Altitude | 0–20 | 20 · clip((max alt − minimum) / (70° − minimum), 0, 1) |
| Brightness | 0–20 | 20 at mag ≤ 4 falling linearly to 4 at the limit; without a magnitude, surface brightness 16 (≤ 20 mag/arcsec²) to 2 (≥ 24); planets and the Moon 20; otherwise 8 |
| Framing | 0–25 | With a train: deep-sky fill f = major axis / short FOV side scores 25 for 0.3–0.85, tapering below, falling to 5 when a mosaic is needed (f > 1.6); unknown size 10. Discs score 25 at 120–700 px across. A deep-sky target on a planetary train, or a planet on a deep-sky train, keeps a fifth (≤ 5). Without a train, 12.5. |
| Moon penalty | 0 to −25 | With the Moon up at best time: 25 · illumination · clip((70° − separation) / 70°, 0, 1) for galaxies and nebulae; 0.4× for clusters; none for planets |

### Accuracy

Planning accuracy, not pointing accuracy. Fixed objects are transformed once to apparent
(TETE) coordinates at the middle of the dark window, then altitudes follow from spherical
trigonometry with Astropy's apparent sidereal time (well under an arcminute across a
night). The Sun, Moon and planets use the same positions as the chart (topocentric,
geometric). Altitudes are geometric (no refraction), like the chart. The details-card curve
uses the same method; planets there use one topocentric direction for the middle of the
night (they move well under a degree in a night) and the Moon its per-sample ephemeris.
Twilight and rise/set events are refined to about 30 s; sunrise/sunset use a geometric
altitude of −50′ (refraction plus semi-diameter). Displayed clock times are rounded to the
minute. Each night is sampled for 24 h from the site's local mean solar noon (from its
longitude), so a time zone far from the site's own (for example home time for a remote
site) only changes how times are shown; the plan notes such a mismatch.

## Field-of-view frames

Optical trains combine a telescope, an optional focal modifier, a sensor and binning. They
are saved in `optical_trains.json` beside the sites (the built-in defaults are used until
you edit them; **Restore defaults** brings them back). Tick a train in **Frames** to draw
its sensor outline; **Centre on** places frames on the selected target, the view centre or
the mount's current pointing. The ticked trains, frame angle and **Centre on** choice are
remembered in `atlas_frames.json` beside the sites; on a first run the GT71 train is ticked.
A frame too small on screen for its label (for example at whole-sky zoom) is marked with a
small box and its train name.

- Effective focal length = focal length × modifier factor.
- Pixel scale (″/px) = 206.264806 · pixel size (µm) · binning / effective focal length (mm).
- Field (each side) = 2 · atan(sensor side / (2 · effective focal length)), from the
  unbinned physical sensor size.
- Frames are built on the sphere from the anchor, the field and a position angle, with
  densified edges, so they stay accurate at any size and near the poles.
- **Equatorial** mounting: the frame angle is the sky position angle (east of north) of the
  frame's height axis. **Alt-az** mounting (e.g. the Seestar in alt-az mode): the sensor
  stays square to the horizon, so the sky PA is the parallactic angle at the anchor plus
  the frame angle, and the frame turns as the sky does.
- A **nominal** modifier (dashed outline, "(nominal)" label) has a factor that depends on
  spacing; confirm the actual scale with a plate solve.

### Default trains

| Train | Effective FL | Ratio | Scale | Field | Purpose | Mounting |
| --- | --- | --- | --- | --- | --- | --- |
| Seestar S30 Pro | 160 mm | f/5.33 | 3.74″ | 2.24° × 3.99° (portrait) | deep sky | alt-az |
| Seestar S30 Pro · EQ mode (wedge) | 160 mm | f/5.33 | 3.74″ | 2.24° × 3.99° (portrait) | deep sky | equatorial |
| GT71 + 0.8× reducer + ASI2600MC Pro | 336 mm | f/4.73 | 2.31″ | 4.00° × 2.68° | deep sky | equatorial |
| LX200 10" + ASI2600MC Pro | 1600 mm | f/6.30 | 0.48″ | 50.5′ × 33.7′ | deep sky | equatorial |
| LX200 10" + 0.8× reducer + ASI2600MC Pro | 1280 mm (nominal) | f/5.04 | 0.61″ | 1.05° × 0.70° | deep sky | equatorial |
| LX200 10" + ASI662MC | 1600 mm | f/6.30 | 0.37″ | 12.0′ × 6.7′ | planetary | equatorial |
| LX200 10" + Powermate 2.5× + ASI662MC | 4000 mm (nominal) | f/15.75 | 0.15″ | 4.8′ × 2.7′ | planetary | equatorial |
| LX200 10" + 0.8× reducer + ASI662MC | 1280 mm (nominal) | f/5.04 | 0.47″ | 15.0′ × 8.4′ | general | equatorial |

The William Optics Flat 2A 0.8× flattener/reducer is exact (336 mm) on the GT71 it is
designed for. On the LX200 it is used through a home-made adapter, so the 1280 mm figure is
nominal: the reduction of a reducer on a Schmidt-Cassegrain depends on its spacing. The
Powermate's 2.5× is likewise nominal. The LX200 trains assume its EQ6 Pro mount
(equatorial, NEQ6 through INDIGO); the GT71 is used on equatorial mounts. Seestar trains
exist for both its alt-az mode, where the field rotates, and EQ mode on a wedge.

## Solar-System bodies

The Sun, Moon and planets are listed in search, drawn on the chart (true size when larger
than the symbol, the Moon with its phase) and selectable like catalog objects. Their chart
positions are topocentric directions for the chart time. **Slew**, **Sync** and capture
centring recompute the body for the mount's reported site at the actual current UTC. The
Sun is never a slew, sync or capture target: those menu items are disabled and the mount
controller refuses it. Every slew, sync and centring correction is also refused within 20° of
the Sun's position at the actual UTC for the mount's reported site, whatever the chart
time; the menus disable those actions for objects and chart positions that close to the
current Sun. **Sync** is not offered for a right-clicked chart position, because an
arbitrary point cannot have been centred in the telescope.

Positions of the Moon and planets come from bundled NASA/JPL Horizons tables for 2000–2050.
Against Horizons' own topocentric positions at five dates from 2001 to 2049 the largest
error is 0.05″ (the Moon; planets 0.004–0.033″). Astropy's offline built-in ephemeris, which
the app used before, was off by up to 66″ for Saturn and Uranus, 39″ for Jupiter, 20″ for
Mars and 7″ for the Moon at those dates. The Sun, and every body outside 2000–2050, still use
Astropy's built-in ephemeris (expect errors of up to about a minute of arc for the outer
planets); the details card names the source of each position.

## Planets and the Moon up close

Once a disc is at least 12 px across it is drawn with its true orientation: the north
pole's position angle, the oblateness of Jupiter and Saturn as seen from the current
sub-Earth latitude, and the exact phase (the lit area is computed from the Sun's direction,
not a symbol). Poles and rotation follow the IAU WGCCRE models, checked against JPL Horizons
to within 0.06° (the Moon 0.15°). The details card lists the central meridian (for Jupiter
Systems I, II and III), the sub-Earth latitude and the pole angle. The **Planet and lunar
detail** layer turns the markings below on and off.

- **Rings**: Saturn's C, B and A rings and the Cassini Division at their real radii and the
  current opening angle, the far half behind the globe and the near half in front. The card
  gives the tilt B and whether the lit face is turned to us (rings were edge-on on 23 March
  2025). The faint rings of Jupiter, Uranus (epsilon) and Neptune (Adams) are dashed
  outlines: they show the geometry but are not visible in amateur telescopes.
- **Jupiter**: the North and South Equatorial Belts are drawn *schematically* at typical
  latitudes. The **Great Red Spot** is placed from a measured System II longitude plus its
  drift. The built-in value is the BAA Jupiter Section's (79° on 1 December 2025, +0.8° per
  30 days); the card warns once it is more than 90 days old. Right-click Jupiter → **Great
  Red Spot position…** to enter a current JUPOS/ALPO/BAA value, which is saved. The card
  lists the next GRS transits of the central meridian within 24 hours, each with Jupiter's
  altitude.
- **Mars**: the perennial north and south polar caps (approximate sizes), the season
  (areocentric solar longitude Ls, checked against the Mars24 algorithm), which pole is
  tipped towards Earth and which is in polar darkness. The much larger seasonal caps change
  from year to year and are described, not drawn.
- **The Moon**: drawn with its real libration and phase. Craters (≥ 20 km) appear as
  foreshortened rings and are named once they are large enough on screen; maria get italic
  labels. Names come from the IAU/USGS Gazetteer. The card gives the libration, the Sun's
  colongitude and the larger craters and mountains near the terminator, where shadows show
  the most relief.

## Planetary moons

Twenty moons are listed in search after the planets and drawn as small dots once they
separate from their planet: Phobos and Deimos; the four Galilean moons; Mimas, Enceladus,
Tethys, Dione, Rhea, Titan, Hyperion and Iapetus; Ariel, Umbriel, Titania, Oberon and
Miranda; and Triton (layer **Planetary moons**). Each is the planet's own apparent position
plus a bundled NASA/JPL Horizons planet-centred offset at the moon's light-emission time,
so it sits correctly relative to the drawn planet; the fit is within 0.15″ of Horizons.
A moon hidden behind its planet is not drawn; one in the planet's shadow is drawn hollow;
moons in front of the disc are drawn over it and their shadows fall on it as black dots.
The details card gives the offset from the planet, an approximate magnitude from Horizons'
`V(1,0)` (no phase term) and the transit, occultation, eclipse or shadow state. Altitude
curves, slews and the plate-solve field check treat moons like planets. The data covers
2020 to 2035; outside that span the moons disappear until the data is rebuilt.

## Spacecraft

Nineteen deep-space probes are listed in search after the planets and drawn as lavender
diamonds (layer **Spacecraft**, separate from Sun/Moon/planets): Voyager 1 and 2, New
Horizons, Pioneer 10 and 11, JWST, Euclid, Gaia, Europa Clipper, JUICE, Lucy, Psyche, Juno,
Parker Solar Probe, Solar Orbiter, BepiColombo, OSIRIS-APEX, Hera and Hayabusa2. Search also
finds aliases such as *Webb*, *OSIRIS-REx* and *Hayabusa 2*. Earth orbiters (Hubble, the
ISS) are not included; they need frequently refreshed orbital elements.

Positions come from bundled NASA/JPL Horizons trajectories (see the data credits), so no
network access is needed. They are topocentric for the site and corrected for light time:
Voyager 1 is shown where it was about 24 hours earlier. The details card shows distance,
light time, angle from the Sun, the mission note, the Horizons trajectory source, the
covered dates and the bundled interpolation error. Brightness is not modelled. Almost all
of these probes are far too faint to record, but you can see where they are and what they
share a field with. A probe disappears when the chart time is outside its bundled data
(for example Hera after 13 January 2027). Rebuild the data to extend it. Altitude curves
use a position at every sample, so fast Earth flybys (Europa Clipper on 3 December 2026)
are followed. Slews and centring treat probes like planets: they are recomputed for the
mount's reported site at the actual UTC, and the 20° solar-avoidance rule applies. Tonight's
planner does not rank spacecraft.

After a plate solve, the result also lists every Sun, Moon, planet, planetary moon (with
its transit, occultation or eclipse state) or bundled spacecraft inside the measured field at the image's mid-exposure (`DATE-AVG`, or `DATE-OBS` plus half
of `EXPTIME`/`EXPOSURE`), with its pixel position. The check uses the site recorded in the
FITS (`SITELAT`/`SITELONG`, as Seestar files have). AIO Astro's own captures do not record
a site yet, so for those the check is geocentric. A body that the omitted parallax could
carry across the frame edge is listed as *possibly* in the field, with the bound. That
matters for the Moon (about 1°) and JWST (about 0.24°), not for distant probes.

## Data credits

The catalogs and layers are bundled offline; see the
[data credits and licences](../src/aio_astro/data/README.md): HYG stars and OpenNGC
(including its addendum) under CC BY-SA 4.0, and d3-celestial constellation lines, names,
boundaries and Milky Way outlines under BSD-3-Clause. The ecliptic (J2000 mean obliquity
23.4392911°) and galactic equator are computed. Moon and planet positions (2000–2050),
planetary moons and spacecraft come from bundled NASA/JPL Horizons data (fetched 2026-11-21
and 2026-11-28); the Sun and dates outside 2000–2050 from Astropy's built-in ephemeris, with
no download; lunar names from the public-domain IAU/USGS
Gazetteer of Planetary Nomenclature; ring radii from the NASA NSSDCA fact sheets; and the
default Great Red Spot position from the British Astronomical Association Jupiter Section.
