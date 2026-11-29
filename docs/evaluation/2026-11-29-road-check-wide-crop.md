# Wide-crop check for road-check votes (2026-11-29)

> Public data only: the already labelled public Panoramax, Mapillary and KartaView photos. No rides, no paid labelling, nothing posted to OSM.

The first [road check](2026-11-22-delta-road-crop.md) crops tightly around SegFormer's paved/dirt pixels. That crop is good at excluding grass, but on narrow delta lanes it can lose the context that says the brown strip is a concrete slab. The Mekong trusted set gained wrong votes even though it gained many more correct votes.

## What changed

The road check still labels a frame only when CLIP and the road pixels agree. Before accepting that label, it now reads the wider fixed lower crop (`road_crop`, the crop already used by the trained dirt probe) with the original broad road prompts:

- a dirt vote must also lean unpaved in the wide crop (`P(unpaved) >= 0.5`);
- a marginal paved vote (CLIP confidence below 0.55) must be clearly paved in the wide crop (`P(unpaved) <= 0.35`);
- a confident paved vote is kept, because the tight crop is sometimes the only crop that isolates a narrow concrete lane.

A failed check does not flip the frame; it falls back to the original label/probe path and usually abstains. The same brown-concrete failure can occur when the handlebar occlusion read trusts one narrow crop, so a single confident occluded dirt read is also abstained when the broad wide-crop read is confidently paved (`P(unpaved) < 0.3`). Occluded reads supported by both crops are unchanged.

These thresholds were chosen on the trusted Mekong set, then checked unchanged against the regression sets before implementation.

## Result

All runs use the owner's spot-check answers (`--prefer`). Before is current main immediately before this branch.

| Set | Frames right, before | Frames right, after | Unpaved called paved | Paved called unpaved | Way/collection result |
|---|---|---|---|---|---|
| **Mekong dirt** | 89 of 107 | 89 of 103 | 13 → 12 | 5 → 2 | 15 → 15 of 18 ways |
| Mapillary test | 87 of 95 | 87 of 95 | 1 → 1 | 7 → 7 | unchanged |
| Panoramax delta | 129 of 140 | 129 of 140 | 1 → 1 | 10 → 10 | unchanged |
| VN KartaView test | 122 of 131 | 122 of 131 | 7 → 7 | 2 → 2 | unchanged |
| Cần Thơ | 139 of 142 | 139 of 142 | 1 → 1 | 2 → 2 | unchanged |

On Mekong the after run abstains on five frames that previously voted: four clear errors and one unclear frame. No correct voting frame is lost. The remaining two paved-called-dirt errors are direct SegFormer dirt votes, not road-check votes; most remaining unpaved-called-paved errors are the pre-existing broken-asphalt/gravel problem documented in [the Mekong write-up](2026-11-22-mekong-dirt.md).

## Run

```bash
L=docs/evaluation/data
python -m tools.benchmark $L/2026-11-22-mekong-dirt-labels.csv --prefer $L/2026-11-22-mekong-dirt-owner-spot-check.csv \
  --out output/bench/mekong-wide-crop
```

Regression-set scores were reproduced from cached SegFormer class maps and CLIP/probe details; Mapillary, Panoramax and Cần Thơ match the published current-main scores exactly before applying the candidate. The VN KartaView test baseline in this rerun is 122 of 131; the candidate leaves every regression-set frame unchanged.
