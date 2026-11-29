# Hà Tĩnh rerun with the road check (2026-11-29)

> Public data only: Mapillary and KartaView photos, Geofabrik's OSM Vietnam extract, and the public flood layers. Self-hosted Valhalla and PostGIS in Docker. No rides, no partners, no paid labelling, nothing uploaded to OSM.

## Result

The current pipeline matched **9,080 public photos to 671 OSM ways** in Hà Tĩnh. It produced:

- **659 ways with any fused surface label** (634 paved, 25 dirt), against **375** in the 2026-11-22 run — **+284 ways**.
- **218 ways with a confident surface call** (at least 5 votes and 0.7 agreement), against **148** — **+70 ways**.
- **134 review edit proposals** (133 `add`, 1 `change`; 128 `paved`, 6 `unpaved`), against **79** — **+55 ways**. They cover **249.5 km** and remain review files only; nothing was uploaded.

Only **12 covered ways** still have no fused label, against 294 in the first run. The confident-call count is 218 of the maximum 247 allowed by the matched-photo density, so the run is close to the ceiling imposed by imagery and the export rules.

This is a comparison of the current pipeline with the 2026-11-22 province run, **not a pure PR #18 ablation**: the rerun also includes the later handlebar/occlusion, scheduling, streaming-resume and memory-use changes.

## Inputs and coverage

| Measure | 2026-11-22 run | This rerun |
|---|---:|---:|
| Photos inside the outline | 54,676 Mapillary + 532 KartaView | 54,676 Mapillary + 532 KartaView |
| Kept, newest per 50 m cell | 11,045 + 372 = 11,417 | 11,045 + 372 = 11,417 |
| Matched to an OSM way | 9,050 + 7 = 9,057 | 9,073 + 7 = 9,080 |
| Ways with matched imagery | 669 | 671 |
| Road km with matched imagery | 635 | 636.6 |

The imagery set is effectively unchanged. The OSM extract is newer (2026-11-28), with 61,633 roads and 16,315 km against 61,573 roads and 16,289 km in the first write-up, so the small coverage difference is not a model effect. Road-km metrics use the flood layer's road classes and exclude `highway=service` (23 covered ways, 4.2 km).

## Surface output

| Measure | 2026-11-22 run | This rerun | Change |
|---|---:|---:|---:|
| Ways with any fused surface label | 375 | 659 | +284 |
| — paved / dirt | 356 / 19 | 634 / 25 | +278 / +6 |
| Ways with a confident surface call | 148 | 218 | +70 |
| Proposals: add / change / agree / weak | 77 / 2 / 69 / 521 | 133 / 1 / 84 / 453 | +56 / −1 / +15 / −68 |
| Ways in `changes.osc` | 79 | 134 | +55 |
| Proposed tags: paved / unpaved | 75 / 4 | 128 / 6 | +53 / +2 |

The first write-up's 669 was the number of ways with fused rows, not the number with a surface label; the like-for-like baseline is 375 raw labels. Its confident-call baseline is 148 (`add` + `change` + `agree`). The old write-up, README and roadmap now say this explicitly.

The 134 current edit proposals cover 249.5 km. By class they are 51 residential ways (41.0 km), 29 tertiary (52.4 km), 23 secondary including the one change (79.1 km), 21 trunk (45.4 km), 7 primary (28.6 km), 2 unclassified (3.0 km), and one service way. The one `change` is way 427395399, Đê La Giang, tagged `asphalt` but called dirt by 18 votes at 0.722 agreement; like every proposal it needs human review.

## Why the confident-call count has a ceiling

Export marks a way weak unless it has at least five surface votes at 0.7 agreement. In the matched imagery, only **247 of the 671 covered ways** have five or more matched frames, so even a perfect frame classifier could make at most **247 confident calls** under the current thinning and OSM way fragmentation. The run reached **218 of that 247** (88%). Of the 29 eligible ways still weak, some had fewer than five surface-voting frames and others had split votes.

Of the **527 covered ways with no current `surface` tag**, only **158** have five or more matched frames. None of the 19 covered `track` ways reaches five frames. As a result every covered track has a raw label (7.4 km) but none has a confident call. The road check can raise raw labels on many more ways, but confident map gain is limited by imagery density and the minimum-vote rule, especially on short rural ways. This is separate from classifier accuracy.

## Road length by OSM class

`covered` is imagery coverage, `label` is any fused surface label, and `call` is a confident non-weak export call.

| Class | Total km | Covered km | Label km | Call km |
|---|---:|---:|---:|---:|
| trunk | 510.7 | 185.9 | 183.9 | 171.7 |
| secondary | 416.5 | 108.6 | 108.6 | 90.3 |
| primary | 377.2 | 56.9 | 56.9 | 54.8 |
| tertiary | 1,557.9 | 109.1 | 109.1 | 66.8 |
| unclassified | 1,149.3 | 30.4 | 30.4 | 3.0 |
| residential | 10,695.8 | 137.0 | 135.0 | 41.0 |
| track | 1,519.9 | 7.4 | 7.4 | 0.0 |
| other | 87.8 | 1.3 | 1.3 | 0.3 |
| **All** | **16,315.1** | **636.6** | **632.6** | **427.9** |

Coverage still favours main roads: 36% of trunk length is covered against 1.3% of residential and 0.5% of tracks. The new labels close nearly all of the coverage-to-label gap, but confidence thresholds keep rural-road export much lower.

## Runtime

| Step | 2026-11-22 seconds | This rerun seconds |
|---|---:|---:|
| boundary | 28 | 26 |
| imagery | 335 | 25 |
| frames | 1,131 | 665 |
| segment | 12,319 | 8,973 |
| match | 4 | 5 |
| flood | 53 | 72 |
| fuse + export | 5 | 7 |
| db | 8 | 13 |
| summary | — | 1 |
| **Total** | **13,883 (3 h 51 min)** | **9,787 (2 h 43 min)** |

The rerun's imagery, frames and match seconds sum two passes because KartaView was integrated after the Mapillary pass. Segmentation labelled 11,417 current photos (plus three orphaned files left by re-thinning, which cannot enter fusion) in 8,973 seconds, about 0.79 seconds per photo wall-clock with four workers. The first flood pass took 438 seconds because the same UNOSAT activation shapefiles had been extracted under many product pages: 163 overlapping files were only 13 unique shapefiles. Deduplicating exact file contents and skipping non-overlapping EMS flood polygons produced byte-identical `flood_risk.csv` in 72 seconds, with resident memory during shapefile loading under 1 GB instead of several GB.

The runtime comparison is not controlled: the first run lost about an hour to a one-process start, the rerun had warm imagery metadata caches, and the public flood archives differ. It does show that the extra road-check work did not make the province run slower overall on this machine.

## Output and checks

- `ways.csv`: 671 rows; 634 paved, 25 dirt, 12 blank.
- `proposals.csv`: 133 `add`, 1 `change`, 84 `agree`, 453 `weak`.
- `changes.osc`: 134 ways, review only.
- PostGIS rows for `Tỉnh Hà Tĩnh`: `roads` 61,633, `votes` 671, `proposals` 671, `flood` 61,633.
- Flood risk on all roads: 18,378 high, 10,099 medium, 33,156 low. Of the 218 confident-call ways, 158 are high risk because the imaged main roads run along the coastal plain.
- Tests: 214 passed, 4 skipped.

## Caveats

- Nobody has spot-checked these Hà Tĩnh surface calls. The Mekong evaluation for the road check added correct votes but also added some paved/dirt confusion; tuning that error increase is separate work.
- This is not a pure road-check ablation. The current pipeline also reads occluded handlebar roads, arbitrates them with visible road evidence, schedules one run per worker and streams/resumable segmentation rows.
- Coverage is where public imagery exists and favours main roads. Rural lanes remain limited by missing or thin imagery, not just by classification.
- Flood risk is mapped satellite water and elevation, not passability. Width remains blank on public imagery.
- The review export is input for a person. Nothing was posted to or edited on OSM.
