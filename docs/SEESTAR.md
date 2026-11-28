# Seestar S30 Pro: exposure, gain and plate solving

This guide covers the Seestar S30 Pro **telephoto** camera when AIO Astro controls it over
Alpaca. It explains the exposure/gain presets, how to test exposures longer than the
Seestar app's 1-minute limit, and why some centring frames would not plate-solve. For
connection details (ports, device numbers, unsupported driver properties) see the
[mount connection guide](MOUNT_CONNECTIONS.md#seestar-driver-compatibility).

Everything here is a **starting point measured on Peter's own files**. None of it is a
promise for another night, target, altitude or firmware.

## Evidence

| Source | What it showed |
| --- | --- |
| Live Alpaca capabilities, telephoto camera (work log 2026-10-18) | Gain 0–600; exposure 0.00003–2,000 s with 1 µs resolution; offset fixed at 0; 1×1 binning; one readout mode. Filter wheel names Dark / IR / LP. |
| 599 Seestar-app exports in `~/Astro Images` (C27, IC 1805, IC 1848, M31 and a dark) | **Every** sub is `EXPTIME` 60 s, `GAIN` 200, `FILTER` LP, `EQMODE` 1, `FOCALLEN` 160, bias ≈ 1109 ADU. The 60 s sky background median is only ~200–400 ADU above bias (1,300–1,500 of 65,535); the saturated fraction is ≤ 3 × 10⁻⁵. |
| AIO Astro captures, `~/Pictures/AIO-Astro/2026-10-27` | 30 s at gain 100 and gain 10, and 20 s at gain 0 (science, LP); 2 s at gain 200 (centring, LP). Offline ASTAP (D80) solved **all** of them at **3.68″/px**. |
| The same 2 s gain-200 centring frames | Solved with image height 3.0–4.6°; **failed** at 2.24° and 2.6°. |
| 0.08 s frames (18 Oct) | 0–2 stars; never solve. |
| Autofocus at 2 s, gain 0 | Marginal: few measurable stars. |

Two conclusions follow:

1. **Dynamic range is not what limits Seestar sub length.** A 60 s sub uses well under
   1 % of the sensor's range for sky background. The practical limit is tracking (EQ
   mode) or field rotation (alt-az mode).
2. **Gain was not why centring failed.** The plate-solving image height defaulted to 1°.
   Seestar frames are portrait, 2160 × 3840 pixels, so the image height is about
   3840 × 3.68″ ≈ **3.93°**. ASTAP searches for the field size it is told, so a 1° (or
   2.2–2.6°) height cannot match.

## Image height for plate solving (the centring fix)

- When a Seestar telephoto camera connects and **Plate solving › Image height** is still
  at its 1° default, AIO Astro sets it from the Seestar optical train (≈ 3.99° from
  2.9 µm pixels at 160 mm) and logs the change. A height you entered yourself is kept.
- **Use optical train** sets Image height from the train highlighted (or first ticked)
  in **Sky atlas › Frames**, for any telescope.
- The hint under Image height repeats: *Seestar S30 Pro frames are portrait: ≈3.9–4.0°
  tall.* The D80 database covers 0.15–6° fields, so it suits the Seestar.
- The nominal 3.74″/px (2.9 µm at 160 mm) differs slightly from the measured 3.68″/px;
  either height is well inside ASTAP's tolerance. A solved frame gives the measured scale.

## Exposure presets

When the connected camera's name identifies the Seestar S30 Pro telephoto camera (for
example *Seestar S30P-PCD Telephoto Camera*), **Camera & accessories** shows **Seestar
exposure presets**. The wide-angle camera and other cameras have no presets.

Choosing a preset **only fills pending edits**:

- the pending **Gain** in Camera exposure controls;
- the pending **Selected filter**, when the filter wheel is connected and the preset
  names a filter (the 5 s hazy-sky preset keeps the current filter);
- the exposure for that purpose: **Capture › Exposure** (science), **Plate solving ›
  Pointing exposure** (plate solve) or **Focus › Exposure** (autofocus).

Nothing is sent until you press **Apply camera settings** (gain, with readback) and
**Apply filter**. Capture stays blocked while edits are pending. Gain is one camera
setting, so centring, autofocus and the sequence all use whichever gain is applied.

Each preset is checked against the limits the driver reports. A preset outside them
(for example a 300 s preset on a driver that reports a 200 s maximum) is listed but
disabled, with the reason in its tooltip. Driver limits are never exceeded.

| Preset | Exposure | Gain | Filter | Mounting | Basis |
| --- | --- | --- | --- | --- | --- |
| Plate solve / centring | 2 s | 200 | LP | either | 27 Oct centring frames solved 3/3 at the right image height |
| Plate solve, hazy sky or IR filter | 5 s | 200 | unchanged | either | More stars through thin cloud, moonlight or the IR filter |
| Autofocus | 2 s | 200 | LP | either | 2 s at gain 0 was marginal |
| Seestar app equivalent — alt-az | 10 s | 200 | LP | alt-az | The Seestar app's default alt-az sub |
| Alt-az, longer / longest | 20 s, 30 s | 200 | LP | alt-az | Check the Capture field-rotation limit first |
| Seestar app equivalent — EQ wedge | 60 s | 200 | LP | EQ | Matches all 599 Seestar-app subs |
| EQ wedge, longer (experimental) | 90, 120, 180, 240, 300 s | 200 | LP | EQ | Dynamic range allows it; run the exposure ladder first |
| EQ wedge, more dynamic range (experimental) | 300 s | 100 | LP | EQ | Lower gain for bright stars; untested on this Seestar |

## Finding your longest exposure: the exposure ladder

**Camera & accessories › Find my longest exposure** measures, rather than guesses, how
long a sub can be on the night.

1. Point at your target, and if it is an EQ-mode Seestar, make sure it is tracking.
2. Apply the gain and filter you want to test (for example the 60 s EQ preset's gain
   200 and LP). The ladder uses **the settings that are applied** and never changes them.
   If gain or filter changes during the run, it stops.
3. Edit **Steps (seconds)** if you like (default 30, 60, 90, 120, 180, 240, 300). Steps
   are sorted, and any outside the driver's limits are clamped to them.
4. Press **Run exposure ladder**. **Cancel ladder** (or Capture's Cancel) aborts the
   current exposure and keeps every saved frame.

Each step takes one frame through the normal capture path and interlocks, as centring
and autofocus frames do. Frames are saved under
`<Save FITS to>/exposure-test/<UTC time>-<id>/` with `OBSPURP = EXPOSURE_TEST`. They
never enter the live stack. Each frame is measured on linear data:

- stars, HFR and eccentricity (`services/star_quality`, as used by live stacking, but
  counting every detected star rather than stopping at 500, so lost stars in a dense
  Seestar field still fail the star-count check);
- the raw background median, and background above an estimated pedestal (the intercept
  of background against exposure: an estimate of bias, not a measured bias frame);
- the fraction of samples at ≥ 99 % of 16-bit full scale (not reported for other data).

The first step is the reference. A later step **passes** when its eccentricity is no
more than 0.10 above the reference, its HFR at most 1.2 × the reference, its star count
at least 0.8 × the reference, and at most 0.1 % of samples are saturated. The
recommendation is the **longest step that passed**. The ladder stops after two
consecutive failing steps, or after the first step if that step has fewer than five
measurable stars. **Use recommended exposure** fills only Capture › Exposure.

`exposure-ladder.json` in the same folder records the camera, applied gain and filter,
every measurement, pass/fail reasons, the criteria, the pedestal estimate and the
recommendation. It is rewritten after every step, and on cancel or failure. A frame
already saved when Cancel is pressed is still measured and listed.

The result is measured on that night, target and altitude. Wind, cloud, a meridian
crossing, or a lower target can all change it. If a mount is connected in AIO Astro,
the ladder refuses to start unless the mount reports tracking. With an alt-az train
selected, it warns that field rotation and tracking are being measured together.

## Field rotation in alt-az mode

In alt-az mode the Seestar keeps its sensor square to the horizon, so the sky rotates
around the frame centre. With latitude φ, azimuth A (from north through east) and
altitude h:

    ω_field = ω⊕ · cos φ · cos A / cos h,    ω⊕ = 7.2921159 × 10⁻⁵ rad/s

This equals −dq/dt, where q is the parallactic angle. The tests compare it with an
independent Astropy finite difference of q. A star at the frame corner (half the frame
diagonal, r) moves ω_field · t · r, so corner smear stays within one pixel when

    t ≤ pixel scale / (|ω_field| · r_corner).

When **Sky atlas › Frames** has an alt-az train highlighted (the built-in *Seestar S30
Pro* train) and a target is planned, **Capture** shows this limit for the planning site
at the actual current time. It refreshes every 30 s, and warns when the exposure is
longer. It is **advisory only**: it never changes or blocks settings. Rotation is zero
due east or west and grows steeply above about 70° altitude. With the EQ-mode train
selected, no rotation advice is shown.

## Limits

- The presets and criteria come from one Seestar and Peter's files. They have not been
  validated on other units or firmware.
- AIO Astro cannot read the Seestar's alt-az/EQ mode over Alpaca. Highlight the matching
  train in Sky atlas › Frames.
- The Seestar driver does not report exposure start time or duration (Alpaca error
  1024). AIO Astro records request UTC and requested duration with their provenance in
  FITS. The ladder identifies each step by its requested length.
- Experimental presets are untested on Peter's Seestar. Run the ladder before relying
  on them.
- No physical Seestar exposure, ladder run or field-rotation comparison has been made
  with this release. All checks use a local Alpaca peer and the simulator.
