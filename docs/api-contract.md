# windBlick — Initial API contract (v0.1 draft)

## 1. Responsibilities and design decisions

The frontend sends the original image, selected turbines, and optional camera overrides. The backend extracts camera metadata from the uploaded image's EXIF by default. Each camera value is optional and an explicit value takes precedence. The backend fills horizontal position, heading and intrinsics from supported image metadata. For ground photos, it estimates a missing camera elevation from NRW DGM1 and a standing camera-height offset. It samples each turbine base from the same DGM. The frontend does not need to parse or rewrite EXIF. Browser sensors, manual input, and prepared fixtures can supply explicit overrides through the same JSON fields.

This separates capture from rendering and supports future in-browser capture with sensor observations that never become image metadata. “Individual parameters” means independent JSON fields in one complete request, not one HTTP request per field. Each rendering request is self-contained; omitted fields do not inherit values from a previous request.

| Component | Responsibility |
| --- | --- |
| Frontend | Preview and upload the original image with EXIF preserved; allow optional camera corrections; convert any explicitly supplied device readings to the contract convention; select NRW WFS turbines; show results and field-specific errors. |
| Python backend | Decode and normalize image orientation; extract and normalize supported EXIF; apply explicit camera overrides per field; validate the resolved camera; transform coordinates, sample terrain and render. Return effective values and their origins. Keep metadata resolution separate from projection. |
| WFS integration adapter | Read the fixed NRW service, convert source strings/geometry into typed records, and preserve provenance/status. The adapter may run client-side or behind an approved backend proxy; that deployment choice is separate from the rendering contract. |
| Calibration backend | Resolve reference-point heights from DGM1 or DOM1, check quality/coverage, and estimate the camera orientation. The frontend sends matched image pixels and map coordinates, not DSM heights. |

Status is carried for neutral interpretation and possible status-based rendering colours. It also distinguishes the use cases of visualizing approved projects and comparing existing turbines against real photographs. Colour must not imply approval or opposition to wind power.

### Camera resolution from overrides, EXIF and terrain

1. Validate every supplied camera field, including nested values. An invalid override returns `422 VALIDATION_ERROR`; do not fall back to EXIF to hide the error. Omission means fallback; `null`, empty strings, and nonfinite numbers are invalid. Zero is an explicit value.
2. Read supported EXIF and normalize usable values to their documented units, coordinate frames, and image orientation. Resolve the camera's horizontal position using the rules in Section 4. Use a maintained metadata/image library, not a custom binary EXIF parser. Unsupported, ambiguous, or malformed camera tags are unavailable values, not guessed measurements.
3. Merge at individual field level: supplied values win. Omitting `camera`, sending `{}`, or omitting a nested object supplies no overrides for that object. For example, supplying only `camera.orientation.heading_deg` leaves pitch and roll eligible for EXIF fallback. For omitted camera elevation, sample terrain after resolving the horizontal position and other required camera inputs.
4. Validate the resolved camera before projection. Rendering still needs a complete position, orientation, and usable intrinsics. For missing horizontal position, orientation or intrinsics, return `422 CAMERA_PARAMETERS_UNRESOLVED` with all unresolved field paths and actionable reasons. Optional request fields do not make the underlying geometry optional.
5. Return `camera_used` and `camera_value_sources` on success. Explicit overrides keep precedence, including in the optional heading test mode. Reference-point calibration is reserved in v0.1.

Coordinate/frame labels are contract conventions, not estimated measurements: explicit angles use degrees and true north; explicit camera elevation values use DHHN2016 NHN. Omitting such labels does not permit relabelling raw EXIF as compliant data.

### Supported EXIF interpretation and limits

| Target | Backend rule |
| --- | --- |
| Longitude / latitude | Decode `GPSLongitude`, `GPSLatitude` and their hemisphere references. An absent `GPSMapDatum` is interpreted as WGS84 for these GPS fields. Explicit WGS84 labels are accepted. Other labels require overrides. Convert the resulting pair to EPSG:25832. |
| Heading | On an upright original (EXIF orientation absent or 1), use `GPSImgDirection` directly with `GPSImgDirectionRef = T`. For `M`, add magnetic declination from the offline World Magnetic Model for the EXIF GPS position and `GPSDateStamp`, using the model at sea level. An unresolvable date, unsupported location or image requiring rotation or reflection needs an explicit true-north heading. [NOAA magnetic declination](https://www.ncei.noaa.gov/products/magnetic-declination) |
| Pitch / roll | Explicit values in degrees win. For an Apple rear camera, derive both from the MakerNote `AccelerationVector` (gravity in g, device frame). For roll, use the EXIF image axes or infer the dominant gravity axis (`EXIF_ROLL_INFERRED_FROM_GRAVITY`). DJI Mini 4 Pro originals can supply both angles via XMP. |
| Camera elevation | Use the explicit optical-centre elevation in DHHN2016 NHN. For ground photos, default to the NRW DGM1 elevation at the camera coordinates plus 1.60 m. DJI Mini 4 Pro photos require an explicit elevation. The image's `GPSAltitude` and `GPSAltitudeRef` play no role. |
| Intrinsics | Use `FocalLength` in mm where valid. Per-axis effective sensor extents can be derived from the matching `PixelXDimension`/`PixelYDimension`, `FocalPlaneXResolution`/`FocalPlaneYResolution`, and explicit `FocalPlaneResolutionUnit` (inch or centimetre). The declared dimensions must match the stored raster and the digital zoom tag must be absent, 0, or 1. The effective extents swap when the orientation swaps axes. Horizontal FOV can be derived from physical focal length and effective width or estimated from `FocalLengthIn35mmFilm`. |

#### DJI Mini 4 Pro

For upright landscape originals with EXIF model `FC8482`, the backend reads `GimbalPitchDegree`, `GimbalRollDegree` and `GimbalYawDegree` from DJI XMP. Yaw with normal GPS status supplies a true-north estimate when the EXIF heading is unavailable. The backend wraps it into [0°, 360°) and reports `DJI_HEADING_ESTIMATED`. The EXIF heading test mode applies to `GPSImgDirection`. Supply `camera.position.elevation.value_m` in DHHN2016 NHN for these drone photos. DJI relative height is measured from takeoff and the standing-camera default applies to ground photos. [DJI XMP field reference](https://dl.djicdn.com/downloads/Zenmuse_P1/20210510/Zenmuse_P1%20_User%20Manual_EN_v1.2_1.pdf#page=22) [DJI yaw reference](https://developer.dji.com/onboard-sdk/documentation/guides/component-guide-flight-control.html#yaw-control-mode)

The Apple vector's sign conventions are covered by synthetic tests only. An EXIF-only request is valid JSON and returns field errors for measurements that remain unresolved. Malformed camera tags do not prevent rendering when valid overrides supply all affected measurements. Unsafe or unreadable images fail image validation. [CIPA EXIF tag reference](https://www.cipa.jp/std/documents/e/DC-008-2012_E_C.pdf)

## 2. Transport

`POST /api/v0/visualizations` returns the render synchronously.

Send `multipart/form-data` with exactly these two parts:

| Part | Required | Content type | Contents |
| --- | --- | --- | --- |
| `image` | Yes | `image/jpeg` or `image/png` | One non-animated original raster image, preserving available EXIF; binary bytes, not base64. The declared media type must match the bytes. For a JPEG with an auxiliary MPO frame, use the primary raster. The backend normalizes orientation. |
| `parameters` | Yes | `application/json` | UTF-8 JSON object described below. |

Reject duplicate/missing parts and additional image files. In a browser, let `FormData` generate the multipart boundary; do not set the outer `Content-Type` manually. Successful responses use `application/json`; errors use `application/problem+json`.

The endpoint limits the total request body to 22 MiB including multipart overhead,
the image to 20 MiB and 25 million decoded pixels, the JSON part to 1 MiB, the turbine
list to 100 and the encoded image to 40 MiB before base64. Each server process allows
two concurrent renders. A busy process returns `RENDER_CAPACITY_EXCEEDED`.

## 3. Shared types and general rules

| Type | Definition |
| --- | --- |
| `Id` | Nonempty string, at most 128 characters; unique within its request collection. |
| `Number` | Finite JSON number. Numeric strings, `NaN`, and infinity are invalid. |
| `Timestamp` | RFC 3339 date-time with explicit UTC offset, preferably `Z`. |
| `ProjectedCoordinates` | `{easting_m, northing_m}` in ETRS89 / UTM zone 32N (EPSG:25832). Both values are metres. Used for turbines, reference map points, and the effective camera position. |
| `CameraGeographicCoordinates` | Camera input only. WGS84 (EPSG:4326) `{longitude_deg, latitude_deg}` in decimal degrees. Longitude −180…180, latitude −90…90. |
| `Elevation` | `{value_m, datum, source, uncertainty_m?}`. v0.1 uses absolute height above NHN in DHHN2016: `datum: "DHHN2016_NHN"`. `source` is `survey`, `user_input`, `fixture`, or `backend_model` for turbine inputs; camera overrides and resolved camera elevations also allow `exif`. Optional uncertainty is a nonnegative number in metres. |
| `Position` | `ProjectedCoordinates`. The effective camera position includes its resolved `elevation`. A legacy turbine request can still include an `elevation` object. The backend uses NRW DGM1 for the turbine base. |
| `CameraPositionOverride` | Optional horizontal camera fields from one coordinate system, plus optional `elevation`. The backend fills omissions from usable EXIF in the same coordinate system before returning an effective EPSG:25832 position. |
| `PixelPoint` | `{x_px, y_px}`, finite subpixel coordinates in the backend-normalized image. |
| `FieldProvenance` | `{source, observed_at?, note?}`. Source: `exif`, `device_sensor`, `user_input`, `wfs`, `fixture`, or `derived`. |

Unknown optional values are omitted, not sent as empty strings or `null`. Zero is a real number, never a missing-value marker. Turbine status is required and accepts only `operating` or `approved`. Missing, unknown, and unsupported statuses are validation errors; there is no fallback status. Unexpected fields are rejected in requests to catch spelling mistakes; clients ignore additional response fields. Breaking changes to an adopted contract require a new version. This coordinate change revises the in-development v0.1 draft. Update clients that send geographic turbine positions or read geographic coordinates from the effective camera position. `api_version` must equal `"0.1"`.

EPSG:25832 is the horizontal CRS for additional spatial input and for backend calculations. Only the camera position input also accepts WGS84 fields. The field names identify the CRS, so no separate CRS field is sent. The [camera conventions](camera-conventions.md#coordinates-and-heights) define the conversion to the camera-relative frame and its alignment with true north.

### NRW DGM1 terrain sampling

The backend samples the containing 1 m raster cell from the Geobasis NRW WCS 2.0.1 coverage `nw_dgm` in EPSG:25832. Heights are metres NHN in DHHN2016. Turbine base elevations use the terrain sample directly. The automatic camera elevation adds **1.60 m**, a rounded standing eye-level assumption informed by the median eye heights of 1.515 m and 1.630 m in BAuA's Table 5.1. It is intended for hand-held photos taken from the ground. A surveyed or otherwise known optical-centre elevation can be sent as an explicit override. [Geobasis NRW DGM1](https://www.bezreg-koeln.nrw.de/geobasis-nrw/produkte-und-dienste/hoehenmodelle/digitale-gelaendemodelle/digitales-gelaendemodell) [BAuA Ergonomiekompendium](https://www.baua.de/DE/Angebote/Publikationen/Berichte/F2116-2.pdf?__blob=publicationFile&v=3)

Terrain requests go to the fixed NRW WCS endpoint and send only grid-cell coordinates. The service requires outbound HTTPS. The backend reuses a cell within one visualization request and uses a 3-second timeout per cell, a 30-second shared lookup budget and a 64 KiB response limit. Missing coverage returns `422 TERRAIN_NO_DATA`. A timeout or unusable upstream response returns `503 TERRAIN_SERVICE_UNAVAILABLE`. [WCS service documentation](https://www.bezreg-koeln.nrw.de/system/files/media/document/file/geobasis_webdienste_anleitung_wcs.pdf)

## 4. Request fields

R = required in the JSON request; O = optional in the request. All camera fields are O. The backend requires a complete camera after EXIF and terrain resolution. Intrinsics variants describe complete resolved inputs, not mandatory request fields.

### Root and image

| Field | Type | Required | Meaning / validation |
| --- | --- | --- | --- |
| `api_version` | String literal | R | `"0.1"`. |
| `visualization` | Enum | O | `schematic` (default) or `blender`. |
| `animation` | Boolean | O | Defaults to `false` for PNG output. Set to `true` in schematic mode to return a looped GIF. |
| `image` | ImageDescription | O | Optional assertions about the backend-normalized image; the binary multipart image is still required. |
| `camera` | CameraOverrides | O | Partial, independently editable camera overrides. Omitting them enables EXIF and terrain defaults. |
| `turbines` | Turbine[] | R | 1–100 complete turbine records. Input order also defines fallback numbering. |
| `assume_turbines_in_frame` | Boolean | O | Enable the temporary EXIF heading test mode. Defaults to `false`. |
| `occlusion` | Object | O | Experimental foreground masking using NRW DOM1. |
| `occlusion.enabled` | Boolean | O | Defaults to `true`. Set to `false` to render without DOM1 masking. |
| `occlusion.min_distance_m` | Number | O | Ignore the surface within this horizontal distance from the camera, in metres. Range 0–500, default 20. Only used when masking is enabled. |
| `provenance` | Map of JSON Pointer → FieldProvenance | O | Origin of selected parameter values, e.g. `/camera/orientation/heading_deg`. Pointers must resolve to submitted parameters outside `provenance` itself. No duplicate copy of raw personal metadata. |
| `reference_points` | ReferencePoint[] | O | Up to 10 photo/map matches that calibrate the camera orientation. See [reference point calibration](#6-reference-point-calibration). Omit or send `[]` to skip it. |
| `image.width_px` | Positive integer | O | Expected width after backend EXIF orientation normalization; verify against decoded pixels. |
| `image.height_px` | Positive integer | O | Expected height after backend EXIF orientation normalization. |
| `image.orientation` | String literal | O | `"normalized"` asserts that uploaded pixels are already upright and EXIF orientation is absent or 1. Omit for original photos. |
| `image.captured_at` | Timestamp | O | Actual photo capture time, if known. Do not substitute upload time. |

**Normalization:** Upload the original file by default; do not re-encode it merely to preview it or write corrections into EXIF. The backend reads metadata before applying EXIF rotation/reflection exactly once, then renders in the upright image frame. For example, a 1200 × 800 stored raster rotated by 90° produces an 800 × 1200 normalized raster. Optional dimension assertions describe that normalized result. An explicit `image.orientation: "normalized"` assertion conflicting with EXIF returns `IMAGE_NOT_NORMALIZED`. Missing orientation means identity; malformed/unsupported structural orientation returns `INVALID_IMAGE`. Preview, camera overrides, and reference points must use the same normalized frame. EXIF-derived pose and intrinsics must be transformed into that frame together with the pixels.

Cropping/resizing/re-encoding is not required for the MVP. If a client nevertheless submits an edited raster, it must remove stale camera tags and supply affected effective parameters, retaining only metadata that still applies. Missing values cannot be reconstructed from stripped EXIF. Do not copy private EXIF into the output image or logs; retain original uploads only for request processing. A suitable established orientation operation is documented by [Pillow ImageOps.exif_transpose](https://pillow.readthedocs.io/en/stable/reference/ImageOps.html#PIL.ImageOps.exif_transpose).

Pixel centres use origin `(0, 0)` at the top-left, x rightwards and y downwards. Valid reference-point centres satisfy `0 <= x_px <= width_px - 1` and `0 <= y_px <= height_px - 1`. Projection results may fall outside these bounds. Intrinsics and reference points always belong to this exact backend-normalized raster, not the preview's CSS dimensions.

### EXIF heading test mode

Set `"assume_turbines_in_frame": true` at the request root when testing photos where the supplied turbines are expected in the image. Supply the other required camera values as usual. The mode needs a usable EXIF heading and an omitted `camera.orientation.heading_deg`.

If no silhouette of any selected turbine intersects the raster at the EXIF heading, test offsets of +90°, −90°, and +180°. Apply an offset only when exactly one alternative places at least part of a turbine in the image. Keep the EXIF heading if the original projection already intersects the raster or the alternatives give zero or multiple matches. The check uses the same geometry as the renderer. A match establishes geometric intersection only.

### Schematic rotor animation

Set `"animation": true` at the request root. This requires `"visualization": "schematic"` or its default. The API returns `422 VALIDATION_ERROR` at `/animation` if Blender is selected.

The generic three-blade rotor turns clockwise as seen from the front at an illustrative 12 rpm, close to the rated 12.1 rpm of the NREL 5 MW reference turbine. The renderer samples at 24 frames per second, or 3° per frame. The three blades repeat every 120°, so the GIF loops 40 samples in about 1.67 s. GIF delays use centiseconds, and identical consecutive frames can be stored as a single longer frame. [Reference turbine, Table 1-1](https://docs.nlr.gov/docs/fy09osti/38060.pdf#page=13) · [Adobe animation timing](https://helpx.adobe.com/ph_fil/animate/desktop/using/time.html) · [GIF89a specification](https://www.w3.org/Graphics/GIF/spec-gif89a.txt)

The same DOM1 foreground is computed at most once per turbine and applied to every frame. GIFs use a shared indexed palette, composite transparency onto white, and have a maximum longer edge of 1280 pixels without upscaling. The photo and projected foreground use the same resizing transform. Camera intrinsics and projected hubs stay in the normalized input raster's coordinates. To map them to GIF pixels, apply `(pixel + 0.5) * output_size / source_size - 0.5` on each axis.

### Blender visualization

Set `"visualization": "blender"` at the request root. Blender uses the resolved camera and the same turbine dimensions, terrain elevations, foreground masking and output coordinates as the schematic mode. The renderer fits the shaft height to the hub height and scales the rotor, spinner and nacelle together to the rotor diameter. Tower width follows the geometric mean of the asset's hub-height and rotor-diameter scale factors. The tower taper, nacelle shape and red-white blade markings represent a generic model. The fixed rotor faces the observer. The renderer renders a padded rectangle around each projected mesh and composites it onto the full photo. Foreground masking uses the existing approximation at the turbine plane.

An explicit `image.captured_at` takes precedence over EXIF `DateTimeOriginal` paired with `OffsetTimeOriginal`. The backend uses the camera location and timestamp to calculate true-north solar azimuth and elevation. Direct sunlight is added when the sun is above the horizon. Missing or unusable timestamps and sun elevations below the horizon use diffuse lighting. The lighting estimates the solar direction and uses a generic sky and exposure.

Blender runs in a single subprocess per request. A 30-second limit applies to that subprocess. Its work is also bounded by 40 million crop pixels across all turbines. The API reports `503 BLENDER_UNAVAILABLE`, `503 BLENDER_TIMEOUT`, or `422 BLENDER_WORK_LIMIT` when the selected renderer cannot complete. The [backend setup](../backend/README.md#blender-rendering) documents the pinned runtime and model.

### Experimental DOM1 occlusion

The backend uses DOM1 masking with a 20 m exclusion radius when `occlusion` is omitted. Add this object at the request root to compare with the unmasked render.

```json
{
  "occlusion": { "enabled": false }
}
```

The backend fetches Geobasis NRW coverage `nw_dom` via WCS 2.0.1. It uses native 1 m EPSG:25832 GeoTIFF cells with absolute DHHN2016 heights in metres NHN. DGM1 still controls the turbine base and the default camera height. The DOM1 WCS receives the bounding coordinates of the required raster windows. [DOM1 metadata and coverage](https://data.gov.de/suche/daten/digitales-oberflachenmodell-1-nw) · [Data licence Germany Zero 2.0](https://www.govdata.de/dl-de/zero-2-0)

For each projected turbine, the backend traces sightlines spaced about 1 m apart across the vertical turbine plane. The highest apparent surface on each ray forms an edge below which turbine pixels are masked. The renderer projects that edge with the effective camera pose and intrinsics and applies the mask to the turbine's own silhouette. The photo and its original foreground pixels remain the source of the composite. The mask is internal to the compositor.

The 20 m exclusion is an initial allowance for uncertain camera positions. Set it to `0` to check the near foreground or increase it to test sensitivity. A larger value can ignore real foreground obstacles. The last 1.5 m of each ray are also excluded to avoid returns from the selected turbine itself. The result depends on the camera position, height, heading, pitch, roll, lens model, and the resolution and date of the surface scan. DOM1 treats each cell as a solid surface, so it can mask through foliage gaps or miss smaller or newer objects.

DOM1 is enabled by default. The backend fetches compact areas in one window. For bounding windows larger than 1 million cells, it selects the 256 m grid tiles crossed by the sightlines and groups adjacent tiles in each row into WCS windows. It loads up to four of those windows concurrently and reuses tiles across turbines within the request. Sightlines still use the native 1 m cells and the same camera and target exclusions.

The backend checks a shared 30-second DOM1 budget between reads and rays, uses socket timeouts of up to 10 seconds, and limits downloads to 2 million cells per window and 6 million across a request. If the required cells are unavailable or the limits are exceeded, the API renders that turbine without masking and reports the reason. Already evaluated masks still apply.

### Camera position and orientation

| Field | Type | Required | Meaning / validation |
| --- | --- | --- | --- |
| `camera.position` | CameraPositionOverride | O | Partial optical-centre position. Choose EPSG:25832 or WGS84 for its horizontal fields. |
| `camera.position.easting_m`, `camera.position.northing_m` | Number | O | Easting and northing in metres (EPSG:25832). Each overrides the corresponding projected axis. |
| `camera.position.longitude_deg` | Number | O | WGS84 longitude, −180…180. Overrides only longitude. |
| `camera.position.latitude_deg` | Number | O | WGS84 latitude, −90…90. Overrides only latitude. |
| `camera.position.elevation` | CameraElevationOverride | O | Optional `value_m`, `datum`, `source`, `uncertainty_m`. An explicit `value_m` is in DHHN2016 NHN; omitted `datum` means that contract convention and omitted `source` means `user_input`. When `value_m` is omitted, use the DGM1 sample plus 1.60 m with `source: "backend_model"`. |
| `camera.orientation` | OrientationOverrides | O | Partial orientation object; `{}` means no orientation overrides. |
| `camera.orientation.heading_deg` | Number | O | Camera viewing azimuth, clockwise from true north: `0 <= h < 360`. North 0, east 90, south 180, west 270. |
| `camera.orientation.pitch_deg` | Number | O | Optical-axis elevation angle, positive upwards; `-90 < p < 90`. |
| `camera.orientation.roll_deg` | Number | O | Camera rotation around its viewing axis; `-180 <= r < 180`. Exact axis convention below. |
| `camera.orientation.north_reference` | String literal | O | `"true"`; this convention also applies to explicit headings when omitted. It does not override a magnetic EXIF reference. |
| `camera.intrinsics` | IntrinsicsOverrides | O | Partial values from one variant below; every member, including `kind`, is optional. |

**Horizontal camera resolution.** Reject a `camera.position` containing both projected and geographic fields with `422 VALIDATION_ERROR`. If the request supplies WGS84 fields, complete any missing axis from usable WGS84 EXIF, then project the resolved pair once to EPSG:25832. If it supplies projected fields, use those values directly. When one projected axis is missing, project a complete usable EXIF GPS pair first and take the missing axis from that result. With no horizontal override, project the complete usable EXIF pair. If an axis is still missing, return `CAMERA_PARAMETERS_UNRESOLVED`. Elevation is resolved independently.

Pitch, roll, heading and elevation are optional in the request. Pose fields that neither explicit inputs nor usable EXIF supply remain errors. A user may explicitly assume zero for an angle, with `user_input` provenance and a note; the backend must not make that assumption invisibly. Uncertainty/source metadata for an overridden measurement must not be inherited from the displaced EXIF measurement. A supplied source/uncertainty describes the effective value but does not certify its correctness.

**Device-to-camera conversion:** Browser `alpha/beta/gamma` are device-axis rotations, not contract heading/pitch/roll. A capture adapter must account for the selected front/rear lens, display orientation, mirroring, and image normalization, then convert the resulting optical frame. There is no universally correct `heading = alpha` shortcut. Retain observation timestamps in provenance when available; unavailable true north requires manual orientation. Validate the adapter with known directions/tilts on real devices. This conversion does not move the backend's world-to-image projection into the frontend. See the [W3C orientation model](https://www.w3.org/TR/orientation-event/).

See [camera orientation](camera-conventions.md#camera-orientation) for the camera axes, rotation equations and the link between true north and the local world frame.

### Camera intrinsics: optional overrides within one variant

A physical focal length alone is insufficient to determine image scale. All fields below are optional overrides. A complete variant must be resolved before rendering. Select the variant with optional `kind` or infer it from the supplied fields. With no intrinsic overrides, prefer complete physical intrinsics from EXIF and fall back to a usable horizontal FOV. A selected or inferred variant stays fixed. Fill omitted members with usable EXIF and documented conversions. For example, `{"focal_length_mm": 6}` overrides focal length and still requires usable EXIF sensor extents or further overrides.

| `kind` | Fields | Request requirement | Interpretation |
| --- | --- | --- | --- |
| `horizontal_fov` | `horizontal_fov_deg`: Number | O | Effective horizontal field of view of the submitted image, strictly between 0° and 180°. Assumes square pixels and a centred principal point. |
| `physical_focal_length` | `focal_length_mm`, `sensor_width_mm`, `sensor_height_mm`: positive Numbers | O, each field | Actual focal length and effective sensor extent represented by the submitted raster, in its final orientation and crop. |
| `calibrated` | `fx_px`, `fy_px`: positive Numbers; `cx_px`, `cy_px`: Numbers | O, each field | Intrinsics already expressed for the submitted raster. Principal point must lie within the image in v0.1. |

For the 35 mm estimate, scale the 36 × 24 mm frame diagonal by the normalized raster's width-to-diagonal ratio. A finite `DigitalZoomRatio` greater than 1 divides that effective width before converting it to a horizontal field of view. This follows the EXIF convention that the 35 mm equivalent describes the lens before digital zoom. For example, 24 mm with a 2× crop projects like 48 mm on the same raster. A missing ratio, 0, or 1 leaves the estimate unchanged. Apple cameras (`Make` is `Apple`) deviate from this convention: their 35 mm equivalent already includes digital zoom, so the ratio is not applied and not listed in the provenance. An EXIF pixel dimension that disagrees with the stored photo disables the estimate. Cropping, stabilization and inconsistent metadata can introduce error. The response reports `EXIF_APPROXIMATE_FOV` and records `DigitalZoomRatio` in the focal-length provenance when applied. It reports `EXIF_MAGNETIC_HEADING_CORRECTED` when declination was applied. Supplied intrinsics describe the final image crop and take precedence. [CIPA diagonal convention](https://www.cipa.jp/std/documents/e/DCG-X001-2018_E.pdf) [CIPA EXIF tags, E.2.9–10](https://www.cipa.jp/std/documents/e/DC-008-2010_E.pdf)

The backend reports the v0.1 pinhole approximation. Strongly distorted images may be unsuitable. Supporting distortion coefficients requires a named model and an agreed contract revision.

### Turbine

| Field within `turbines[]` | Type | Required | Meaning / validation |
| --- | --- | --- | --- |
| `id` | Id | R | Request identifier for results, errors, and UI selection. Unique within the request. |
| `name` | String, 1–200 chars | O | Human-readable source name; output label falls back to `Turbine 1`, `Turbine 2`, etc. by input order. Names need not be unique. |
| `position` | Position | R | Required `easting_m` and `northing_m` in EPSG:25832. Base elevation comes from the DGM1 cell. Legacy `position.elevation` remains accepted for existing clients. |
| `hub_height_m` | Number in `(0, 500)` | R | Hub centre above the turbine base in metres. |
| `rotor_diameter_m` | Number in `(0, 500)` | R | Rotor diameter in metres. |
| `turbine_type` | String, 1–200 chars | O | Manufacturer/model/type description if present. Not required by the schematic geometry. |
| `status` | Enum (string) | R | `operating` or `approved`, derived from the selected WFS layer. `approved` does not establish the current construction state. |
| `source` | TurbineSource | R | Provenance described below. |

`TurbineSource` fields: required `dataset: "nrw_renewable_energies_wfs"`, `feature_type` (one of the two supported full WFS layer names listed below), `feature_id` (string), `retrieved_at` (Timestamp), and `raw_status` (source status/layer label). Optional `unit_id` stores the source unit number and `data_as_of` preserves the source data-date text. `feature_type + feature_id` identifies the WFS record; reject repeated selection of that pair within one request.

The frontend submits a complete normalized snapshot of each selected record. The renderer validates it but does not re-query WFS by ID, fetch a client-supplied URL, or silently replace values. This makes a rendering reproducible. It does not certify client-supplied data as authentic. Normal product use takes dimensions from the selected WFS record; the contract's explicit values do not imply free turbine placement or a new dimension-editing UI.

An out-of-range or missing dimension rejects the request with a field-specific error. A missing name or turbine type is allowed. The schematic rotor yaws horizontally toward the camera position, with one blade pointing up. This gives a broadside view of the rotor at that viewpoint. The filled 2D silhouette uses the supplied hub height and rotor diameter. Tower and blade widths follow nominal proportions of the rotor diameter. The response identifies the schematic orientation.

## 5. NRW WFS adapter: verified source mapping

Checked on 9 November 2026 using [GetCapabilities](https://www.wfs.nrw.de/umwelt/erneuerbare_energien_wfs?SERVICE=WFS&REQUEST=GetCapabilities), DescribeFeatureType for the operating/approved layers, and one sample feature from each. This establishes schema and sample behaviour, not completeness of every record.

| Source | Contract target / rule |
| --- | --- |
| `msGeometry` | `position.easting_m` and `position.northing_m` in EPSG:25832. Read the geometry CRS and axis order. Map an already compatible tuple directly and transform other source CRSs at the adapter boundary. The backend samples the absolute base elevation from NRW DGM1. |
| `nabenhoehe_m` | `hub_height_m`. Source schema declares a string; parse and validate explicitly. |
| `durchmesser_m` | `rotor_diameter_m`; likewise parse the source string. |
| `name_einheit` | Optional `name`; omit empty text. |
| `anlagentyp` | Optional `turbine_type`; omit empty text. |
| `einheitennummer` | Optional `source.unit_id`. Preserve feature identity separately. |
| `stand` | Optional `source.data_as_of`. This is not the planning status. |
| Feature identifier / layer | `source.feature_id` and `source.feature_type`; preserve provider identity rather than generating a display name as an ID. |
| `Windenergieinbetrieb` | `status: "operating"`. |
| `Windenergiegehnemigt` | `status: "approved"`. Preserve this exact service spelling; it does not prove whether construction has started or finished. |
| `Windenergiestillgelegt` | Outside the current selection/rendering scope. Do not submit these records; the API rejects this feature type. |

The full feature-type names use prefix `erneuerbare_energien_wfs:`. The inspected capabilities expose these three wind layers, but the application accepts only the operating and approved layers. It does not accept decommissioned, unknown, planned, or applied-for records. The adapter filters unsupported records before submission; the API independently validates the status and source layer. Fields in the inspected source schemas are optional, and sample features contain empty text.

A possible later extension is to integrate planned, not-yet-approved turbines from the Marktstammdatenregister (MaStR). This requires checking actual data availability, defining a source adapter and provenance, and agreeing a versioned contract extension. It is not an implemented source, accepted status, or current API requirement.

Use a single `status` string throughout requests and turbine results. It expresses the selected source category rather than two independently inferred lifecycle dimensions. For optional status-based colours, use that same value as the display category. A future colour palette needs a legend and redundant text labels; colours must not change dimensions or projection. The response reports the actual style used. Uniform colouring remains valid for the initial renderer.

## 6. Reference point calibration

Reference points mark the same physical feature in the photo and on the overhead map, for example a pavement corner, a roof ridge end or a church tower. The backend fits the camera orientation to them before rendering.

| Field | Type | Required | Meaning |
| --- | --- | --- | --- |
| `id` | Id | Yes | Unique within the request. Used in diagnostics. |
| `image_point` | PixelPoint | Yes | Click in the backend-normalized photograph, inside its bounds. |
| `map_position` | ProjectedCoordinates | Yes | The same feature on the overhead map, in EPSG:25832. |
| `height_reference` | Enum | Yes | `ground` for a feature on the terrain (NRW DGM1), `surface` for the top of a building, tree or other object (NRW DOM1). |
| `map_source` | String | No | Orthophoto/source identifier for provenance, not a URL to fetch. |
| `map_date` | String | No | Source date/version if known. |

```json
{
  "id": "roof-corner",
  "image_point": {"x_px": 410.5, "y_px": 380.25},
  "map_position": {"easting_m": 397971.486, "northing_m": 5774330.976},
  "height_reference": "surface"
}
```

There is no elevation field. The backend reads the height of the 1 m cell containing the point, in DHHN2016. A feature halfway up a wall has no height in either model and cannot be used. DOM1 has its own survey date and can differ from the photo.

**Solver.** Camera position and intrinsics stay fixed. Heading and pitch are always fitted. Roll is fitted when two points are at least 10 degrees apart in both the photo and the world, and then moves at most 45 degrees from its starting value or from level. The fit is a non-linear least squares over the difference between the clicked and the predicted sightlines, from several starting headings.

**Starting values.** `heading_deg`, `pitch_deg` and `roll_deg` from overrides or EXIF are optional when reference points are given. An unfitted roll keeps its starting value, or 0 if unknown. Position and intrinsics must still resolve as usual. Position errors are not corrected: 5 m at a point 50 m away is about 6 degrees. Prefer points at least 100 m away and spread across the photo.

**Result.** `camera_used.orientation` holds the calibrated angles. Fitted and assumed angles have `source: "derived"` and `input_paths: ["/reference_points"]`. The EXIF heading test mode does not apply. `calibration` contains:

| Field | Type | Meaning |
| --- | --- | --- |
| `applied` | Boolean | `true`. Without reference points the object is `{ "applied": false }`. |
| `solved` | String[] | Fitted orientation fields. |
| `initial_orientation` | Object | The known starting angles, for comparison. |
| `rms_error_px` | Number | Root mean square of the point errors. |
| `points` | Object[] | In request order: `id`, `height_reference`, `elevation_m` (NHN), `dataset`, horizontal `distance_m`, `projected_px` (where the calibrated camera sees the map point) and `error_px`. |

A small error shows that the points agree with each other, not that the result is correct. One point always fits exactly.

**Failures.** `422 CALIBRATION_DEGENERATE` for a point within 2 m horizontally of the camera. `422 CALIBRATION_INCONSISTENT` when the RMS error exceeds the equivalent of 1.5 degrees; `errors` lists the remaining error of each point. Missing heights give `422 TERRAIN_NO_DATA` or `422 SURFACE_NO_DATA`, and service failures `503 TERRAIN_SERVICE_UNAVAILABLE` or `503 SURFACE_SERVICE_UNAVAILABLE`.

**Warnings.** `CALIBRATION_UNCHECKED` (one point), `CALIBRATION_ROLL_ASSUMED`, `CALIBRATION_POINT_NEAR` (closer than 100 m), `CALIBRATION_HEIGHT_UNCERTAIN` (the DOM1 cells around a surface point differ by more than 2 m, as at roof edges and in trees) and `CALIBRATION_LARGE_HEADING_CHANGE` (more than 45 degrees from the starting heading).

## 7. Request example and browser submission

[request-example.json](api/request-example.json) supplies complete camera overrides with WGS84 position input and two turbines in EPSG:25832. It requires a photo with normalized size 1200 × 800. [request-exif-example.json](api/request-exif-example.json) omits `camera` entirely. [request-partial-override-example.json](api/request-partial-override-example.json) supplies explicit easting, heading, focal length, pitch and roll. It demonstrates EXIF fallback for northing and sensor extents, and DGM1 estimation of camera elevation. These examples use illustrative coordinates, dimensions, camera values and feature IDs.

```js
// originalImageFile is the selected File, with its EXIF preserved.
// parameters contains turbines and any optional camera overrides.
const form = new FormData();
form.append("image", originalImageFile, originalImageFile.name);
form.append(
  "parameters",
  new Blob([JSON.stringify(parameters)], { type: "application/json" }),
  "parameters.json"
);

const response = await fetch("/api/v0/visualizations", {
  method: "POST",
  headers: { Accept: "application/json, application/problem+json" },
  body: form
});
const result = await response.json();
if (!response.ok) {
  // Associate result.errors entries with UI fields via their JSON pointers.
  throw result;
}
// The renderer's result contains base64 output, warnings, and turbine outcomes.
```

The request schema is [visualization-request.schema.json](api/visualization-request.schema.json), JSON Schema 2020-12. It validates the JSON part, not image bytes, CRS transforms, provider authenticity, or all cross-field constraints. The schema enforces the two supported source layers and their matching status values. The schema accepts absent/partial camera objects; it cannot establish EXIF availability or final camera completeness. Enforce metadata resolution, effective-value bounds, provenance bounds, uniqueness, normalized image-size agreement, and resource limits separately.

## 8. Successful response

Return `200 OK` with `Cache-Control: no-store`. v0.1 returns the rendered image inline as base64 so that image and diagnostics arrive together without server-side result storage. This adds approximately one third to the encoded image size; a binary/temporary-URL response can be considered later if measurements justify it.

| Field | Type | Meaning |
| --- | --- | --- |
| `api_version` | `"0.1"` | Contract version. |
| `request_id` | String | Opaque server-generated correlation ID. |
| `visualization` | Enum | The renderer used, `schematic` or `blender`. |
| `lighting` | Object | Blender only. Contains `mode` (`sun_and_sky` or `diffuse_sky`), `source` (`request`, `exif`, or `unspecified`), and `sun_azimuth_deg` and `sun_elevation_deg`. The angles are null when no usable capture time is available. |
| `blender_render_ms` | Integer | Blender only. Subprocess and layer generation time, including Blender startup. |
| `image` | Object | `mime_type: "image/png"` or `"image/gif"`, `encoding: "base64"`, `data` (base64 without a data-URL prefix), and encoded `width_px`, `height_px`. PNG uses the normalized raster dimensions. GIF may be smaller. |
| `animation` | Object | GIF only. Contains nominal `fps`, `rotor_rpm`, encoded `loop_duration_ms`, and the normalized input dimensions `source_width_px`, `source_height_px`. |
| `camera_used` | Object | Effective `position` (`easting_m`, `northing_m` in EPSG:25832 and elevation in DHHN2016/NHN) and `orientation` plus normalized `intrinsics: {fx_px, fy_px, cx_px, cy_px}`. Contains the effective values from overrides, EXIF and terrain. |
| `camera_value_sources` | Object | JSON Pointer into `camera_used` → `{source, input_paths?, exif_tags?, xmp_tags?, dataset?}`. `source` is `override`, `exif`, or `derived`. Record each effective numeric camera value. Projected axes calculated from geographic or EXIF inputs use `derived` and identify the input fields and/or EXIF tags. An explicit projected axis retains `override`. Derived camera elevation carries `dataset: "nrw_dgm1"`. `input_paths` is an optional array of JSON Pointers into the submitted parameters; `exif_tags` and `xmp_tags` list the metadata fields used for the value. Derived intrinsics identify the supplied fields and/or tags used; image-centre defaults come from normalized raster dimensions and the stated pinhole model. Tag names only, never a full raw EXIF dump. Client provenance is supplementary, not a replacement for backend resolution provenance. |
| `turbines` | TurbineResult[] | One result per requested turbine, in request order. |
| `warnings` | Warning[] | Always present, possibly empty; no warning-as-success replacement for invalid required inputs. |
| `calibration` | Object | `{ "applied": false }`, or the [calibration result](#6-reference-point-calibration). |
| `occlusion` | Object | Present when enabled. Contains `dataset: "nrw_dom1"`, effective `min_distance_m` and `elapsed_ms`. For GIFs, the time covers foreground mask computation only. |

`TurbineResult` contains `id`, `label` (name or fallback), `status` (the submitted `operating` or `approved` string), `source` (submitted provenance), `base_elevation` (used `value_m`, `datum`, `source: "backend_model"` and `dataset: "nrw_dgm1"`), `outcome`, `style`, and optional `projected_hub_px: PixelPoint`. Outcomes are `drawn` (including partially masked and clipped turbines), `outside_frame`, `behind_camera`, and, with DOM1 enabled, `occluded` (the projected silhouette has no visible pixels). Projection coordinates can be outside image bounds. The projected hub is omitted if it is not projectable. Draw order is deterministic, with farther turbines first and ties by request order. Silhouette polygons are clipped to the near plane and image borders before perspective projection.

With masking enabled, each in-frame result includes `occlusion`. `{ "status": "applied", "hidden_fraction": 0.25 }` means the mask removed 25% of that turbine's in-frame silhouette pixels before compositing. A skipped mask returns `{ "status": "skipped", "reason": "no_data" }` with `DSM_OCCLUSION_SKIPPED`. The possible reasons are `no_data`, `unavailable`, `work_limit`, and `time_limit`. `DSM_OCCLUSION_ESTIMATED` qualifies the requested visualization, and `TURBINE_OCCLUDED` identifies a fully masked turbine.

For a GIF, a turbine is `drawn` if any frame shows it and `occluded` if it enters the frame but remains fully masked. The fraction describes the first frame with that outcome.

`style` contains a `color_hex` (`#RRGGBB`) and a `category`. The schematic renderer uses `uniform` and blue. Blender uses `model`, with `color_hex` giving the nominal model swatch.

`Warning` is `{code, message, path?, turbine_id?}`; `path` is a JSON Pointer into `parameters`. Example codes: `PINHOLE_APPROXIMATION`, `SCHEMATIC_ROTOR_ORIENTATION`, `TURBINE_OUTSIDE_FRAME`, `TURBINE_BEHIND_CAMERA`, `NO_TURBINES_DRAWN`. Human-readable messages are not stable identifiers. An estimated camera elevation adds `CAMERA_HEIGHT_ASSUMED` with `offset_m`.

When the heading test mode applies an offset, the `EXIF_HEADING_TEST_ADJUSTED` warning also carries `original_heading_deg` (the EXIF-based angle after any magnetic declination conversion) and the signed `offset_deg`. Both are in degrees. `camera_used.orientation.heading_deg` reports the resulting angle. Its provenance is `derived` from the EXIF tags and `/assume_turbines_in_frame`.

If valid turbines are all outside the image/behind the camera, return the photo in the requested output format, all outcomes, and `NO_TURBINES_DRAWN`. If an internal geometry/rendering failure occurs, return an error, not a misleading successful unchanged image. Validation is atomic: one invalid record rejects the whole request; do not silently omit it.

## 9. Errors and validation

Use [RFC 9457 Problem Details](https://www.rfc-editor.org/rfc/rfc9457.html). Each error response contains `type`, `title`, `status`, `detail`, `request_id`, a stable application `code`, and `errors` (possibly empty). Validation entries contain `path`, `code`, `message`. Paths address fields in the JSON parameters model, including omitted camera fields that could not be resolved; use `part: "image"` or `part: "parameters"` for multipart errors instead of a JSON pointer.

| HTTP status | Application codes / examples |
| --- | --- |
| 400 | `INVALID_MULTIPART`, `INVALID_JSON`, `DUPLICATE_PART`. |
| 413 | `REQUEST_TOO_LARGE`, `IMAGE_TOO_LARGE`, `PIXEL_LIMIT_EXCEEDED`, `PARAMETERS_TOO_LARGE`, `TURBINE_LIMIT_EXCEEDED`. |
| 415 | `UNSUPPORTED_IMAGE_TYPE` for an unsupported image signature, mismatched image media type, or animated PNG. A file with a matching JPEG/PNG signature that fails decoding returns `INVALID_IMAGE`. |
| 422 | `VALIDATION_ERROR` (including missing/unsupported turbine status, unsupported source layer, or a status/layer mismatch), `CAMERA_PARAMETERS_UNRESOLVED`, `INVALID_IMAGE`, `TERRAIN_NO_DATA`, `IMAGE_DIMENSION_MISMATCH`, `IMAGE_NOT_NORMALIZED`, `UNSUPPORTED_VERTICAL_DATUM`, `UNSUPPORTED_API_VERSION`, `CALIBRATION_DEGENERATE`, `CALIBRATION_INCONSISTENT`, `SURFACE_NO_DATA`. |
| 500 | `INTERNAL_ERROR` for unexpected backend failures; no traceback or payload echo. |
| 503 | `RENDER_CAPACITY_EXCEEDED`, `OUTPUT_LIMIT_EXCEEDED`, `TERRAIN_SERVICE_UNAVAILABLE` or `SURFACE_SERVICE_UNAVAILABLE`. |

Check explicit version and limit cases before generic schema validation so their codes stay predictable. The renderer has no live WFS dependency once normalized records are submitted, so WFS retrieval errors belong to the source adapter.

```json
{
  "type": "about:blank",
  "title": "Unprocessable Content",
  "status": 422,
  "detail": "Camera parameters could not be resolved from the supplied data.",
  "request_id": "example-request-id",
  "code": "CAMERA_PARAMETERS_UNRESOLVED",
  "errors": [
    {
      "path": "/camera/orientation/heading_deg",
      "code": "EXIF_MISSING_OR_UNUSABLE",
      "message": "No heading override or usable EXIF image direction. Provide a true-north heading in degrees."
    }
  ]
}
```

Use safe image decoding and temporary resource cleanup. Do not log photos, precise locations, or full parameters. Treat names/status text as untrusted display text. No arbitrary remote URL/file reads, server-side commands, or trust in client-provided limits. CORS/HTTPS/deployment controls follow the deployment decision, not client request fields.

### Contract verification required for implementation

- Require both EPSG:25832 axes for each turbine and reject geographic fields there. Verify both camera input representations resolve to the same projected position and reject requests mixing coordinate systems inside the camera position.
- An omitted `camera` and empty camera or nested objects produce identical EXIF resolution and field errors for the same fixture.
- Partial longitude/latitude/orientation/intrinsics overrides replace only supplied values; explicit zero is preserved. Full overrides work without camera EXIF.
- Invalid/null overrides fail validation even if EXIF could supply valid alternatives. Unknown fields and mixed intrinsic variants remain invalid.
- Missing, malformed, unsupported, or ambiguous EXIF produces field-specific unresolved errors when needed, never guessed pitch/roll, sensor size, or height datum. All unresolved fields are reported together.
- Validate EXIF coordinates, north references, height references, and intrinsic conversions using small local fixtures with known expected values. No device database or network dependency is required.
- Rotated/reflected photos normalize exactly once; compare preview/output dimensions, projected locations, and effective intrinsics/pose in the same frame. Optional incorrect image assertions fail.
- Verify `camera_used` and `camera_value_sources` reflect precedence and conversions, and output images/logs do not expose raw EXIF. WFS status/layer and turbine-dimension checks remain unchanged.

The backend HTTP tests use in-memory photographs and assert real rendered pixels,
EXIF fallback and provenance, DGM1 elevation precedence, validation errors and byte limits. Test rasters exercise WCS sampling, DOM1 foreground masking, the near-distance exclusion, and NoData handling offline.

### Technical references

- [Multipart form-data, RFC 7578](https://www.rfc-editor.org/rfc/rfc7578.html): binary image and separate JSON part.
- [OpenCV camera calibration and projection](https://docs.opencv.org/4.x/d9/d0c/group__calib3d.html): intrinsics and pixel-based projection.
- [W3C Device Orientation and Motion](https://www.w3.org/TR/orientation-event/): device-coordinate conventions; capture support must be checked per device.
- [NRW Renewable Energies WFS](https://www.wfs.nrw.de/umwelt/erneuerbare_energien_wfs?SERVICE=WFS&REQUEST=GetCapabilities): source feature types; adapter mapping was inspected live as described above.
- [Problem Details, RFC 9457](https://www.rfc-editor.org/rfc/rfc9457.html): structured HTTP errors.
