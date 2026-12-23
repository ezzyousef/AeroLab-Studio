# Validation against published aramid aerogel fibre data

AeroLab's analysers were run on the raw source-data workbooks of three papers. Each result was compared with the number printed in the paper. When the two disagreed, the raw data decided which one was wrong.

| Paper | Source data | Used for |
|---|---|---|
| **P2**: Fu et al., *Nat. Commun.* 2025 (skin–core vs gradient aramid aerogel fibres) | `2/41467_2025_57646_MOESM8_ESM.xlsx` | tensile |
| **P4**: Xiao et al., *Nat. Commun.* 2026, 17:3335 (hierarchical HANF aerogel fibres) | `4 important one/41467_2026_69790_MOESM11_ESM.xlsx` | tensile, yarn, cyclic, TGA, rheology, thermal transients, statistics |
| **P7**: *Nat. Commun.* 2026 (cellular aramid aerogel fibres) | `7/41467_2026_71723_MOESM5_ESM.xlsx` | tensile, TGA, BET, gel time, orientation, thermal |

The workbooks are licensed CC BY-NC-ND and are **not** copied into this repository. `tests/test_published_data.py` reads them from `AEROLAB_PUBLISHED_DATA` (default `E:\Aramid`) and skips its tests when they are absent.

How to read the verdicts:

- **Agree**: AeroLab reproduces the paper within the scatter the paper itself reports.
- **Paper**: the raw data do not support the printed number (for example a typo, a value from another panel, or inconsistent arithmetic).
- **AeroLab (fixed)**: AeroLab was wrong. It has been fixed, and a test now covers the case.
- **Method**: the result depends on a choice the paper does not state. AeroLab reports the value together with the choice it made.

## 1. AeroLab defects found and fixed

| # | Defect | Found on | Before | After | Test |
|---|---|---|---|---|---|
| 1 | **TGA onset** used a baseline averaged over the first 5 % of points. When the record starts with an isothermal hold, DTG peaks and onset landed on the hold. | P4 Supp. 70b | onset 28 °C | 496 °C: ISO 11358-1 tangent at maximum rate meeting the baseline before the step, on temperature-binned data | `test_tga_onset_ignores_an_isothermal_start` |
| 2 | **Permanent set** of a specimen that goes slack (stress becomes negative on unloading) was read at the crosshead limit, so every cycle gave the same value. | P4 Supp. 51d | 0.562 % on every cycle | interpolated σ = 0 crossing, 5.0 → 5.8 % | `test_permanent_set_is_where_the_load_reaches_zero_not_the_crosshead_limit` |
| 3 | **Automatic modulus window** could choose a straight stretch late in the curve. | P2 Fig. 3a (GAF) | 73 MPa (10.7–12.4 % strain) | 81.0 MPa, window ending before 25 % of the maximum stress (paper 81.9) | `test_gradient_fibre_initial_modulus_is_taken_from_the_start_of_the_curve` |
| 4 | No way to **fix the modulus window** (for example the ISO 527 chord between 0.05 and 0.25 %). | P4, P7 | n/a | `modulus_range` option, validated | `test_fixed_modulus_window_is_honoured` |
| 5 | No **time sweep**, so a gel time could not be read. | P7 Fig. 3a | n/a | crossover accepts Time (s) and labels the crossing as the gel time: 352.2 s | `test_gel_time_from_a_time_sweep` |
| 6 | No **cN/dtex** unit and no tenacity equations. | P4 Supp. 12 | n/a | units cN/dtex and gf/den; equations `tenacity_from_load` and `stress_from_tenacity` (61 equations, each with an oracle test) | `test_yarn_load_strain_and_tenacity`, `test_equation_oracles.py` |

AeroLab's cyclic **cycle counting** was checked and is correct. The sheet note for P4 Supp. 51d says "first 150 cycles", but the three columns hold 175, 68 and 81 cycles.

## 2. New analyses (measurements 15–17)

| Measurement | Output | Checked on |
|---|---|---|
| **Viscosity curve (Cross / Carreau–Yasuda)** | η0, η∞, λ, shear-thinning index, model chosen by AIC on log η. Also a model-free low-rate plateau and a plateau flag that requires both the data and the model to be flat. It warns when η0 is an extrapolation or when a fitted parameter sits at its bound. | P4 Supp. 8b: 2.0 wt% η0 = 3.60 Pa·s (paper 3.4) |
| **Temperature transient (IR camera)** | Initial and steady-state temperature, t63/t90/t95/t99, first-order τ, and ΔT to an optional reference column. It warns when the record is still drifting at the end. | P4 Fig. 5h: t99 = 78.1 / 42.3 s |
| **Azimuthal orientation (WAXS/SAXS)** | FWHM on a circularly averaged profile, with a bootstrap standard error. Also degree of orientation Π, Hermans f (sinφ-weighted, with f = −2·f(hk0) for equatorial reflections) and a Gaussian-fit FWHM as a cross-check. It warns when the width is set by noise. | P7 Supp. 8b; a synthetic profile with FWHM 47.1° gives 47.10 ± 0.19° |

Each one has a SYNTHETIC demo file (`build_assets/make_synthetic_samples.py`), oracle tests in `tests/test_fibre_analysis.py`, and published-data tests.

## 3. Paper 2 (Fu et al. 2025)

| Quantity | AeroLab | Paper | Verdict |
|---|---|---|---|
| SAF UTS / elongation / toughness | 10.99 MPa / 17.85 % / 1.062 MJ m⁻³ | 10.9 / 17.8 / 1.06 | Agree |
| SAF modulus | 115.2 MPa (0.02–0.91 %) | 112.74 | Agree |
| GAF UTS / elongation / toughness | 29.47 / 39.22 / 5.702 | 29.5 / 39.2 / 5.7 | Agree |
| GAF modulus | 81.0 MPa (was 73) | 81.9 | Agree after fix 3 |
| Simulated k reduction 11.7 → 7.0 | 40.2 % | "40 %", and elsewhere "67 %" | **Paper**: 67 % is the increase from GAF to SAF, not a reduction |
| Porosity at ρ = 20.5 / 15.7 kg m⁻³ (ρs = 1.44 g cm⁻³) | 98.58 / 98.91 % | 98 / 98.6 % | **Paper**: these values imply ρs = 1.03 / 1.12 g cm⁻³, inconsistent with each other |

## 4. Paper 4 (Xiao et al. 2026), the priority paper

### Agree

- All 8 draft-ratio curves (Supp. 49e) against the n = 9 means of Supp. 50a, for UTS and elongation.
- The H₂SO₄ series (Supp. 48a) against bars b–e: every UTS, elongation and toughness within ±2 SD.
- Yarn maximum load 12.4 N and elongation 16.2 %; tenacity 2.0 cN/dtex implies 620 dtex.
- Dope viscosity at 1.0 and 2.0 wt% (0.20 and 3.4–3.6 Pa·s).
- Fibre widths 3.41 ± 0.91 nm and 18.36 ± 5.51 nm; Rg (deprotonated) 7.03 nm against 6.95.
- Peak stresses at the cyclic load levels 18.6 / 36.3 / 54.5 MPa.
- Manikin test: HANF-AF 11.17 °C, gradient 21.53 °C; on-body steady difference 3.18 °C (paper 3.1).
- Fabric λ (Supp. 66b): AFs, aramid, silk, cotton and PET means; zeta potentials; Hermans 0.51 → 0.59.

### Problems in the paper

| Statement in the paper | What the raw data give |
|---|---|
| Undrawn fibre "30.4 MPa, Fig. 4d" | Fig. 4d's hierarchical curve peaks at **84.9 MPa**. The 30.4 comes from Supp. 49e (undrafted, 30.48). |
| "271 % enhancement" | 111.2 / 30.4 − 1 = **265.8 %** |
| η0 "3.4 → 29.5 Pa·s (8.4-fold) at 0.5 wt% acid" | Supp. 23c: 8.05 Pa·s at 0.5 wt%; 30.05 at **0.6 wt%**. The tabulated "η0" values are single low-shear readings (at 0 wt% a point at 2.61 s⁻¹), not zero-shear values. |
| 2.5 wt% dope "31.3 Pa·s" (Supp. 8) | Largest measured value **16.98 Pa·s**; low-rate plateau 16.6 Pa·s |
| Gelation-front rate ratio "1.8×" (Fig. 4b) | 0.86× (slopes), 1.38× (point by point), 1.22× (through the origin) |
| TGA "onset > 500 °C" | ISO 11358 onset **496 °C** (DTG peak 526 °C) |
| Thermal-cycling retention "> 97 %" (Supp. 70d) | **94.8 %** |
| Polyimide fabric λ = 75.1, AF SD 1.2 mW m⁻¹ K⁻¹ | Supp. 66b: **59.3** and SD **2.29** |
| Fig. 4h "5.9 / 9.9 µm/K" | Not reproducible from Supp. 57e ΔT (6.8, 4.9 K) and the thicknesses on any basis tried. The Supp. 58b traces end at 41 s with the plate at 96.3 °C, before steady state. |
| Supp. 51d note "first 150 cycles" | The columns hold 175, 68 and 81 cycles |
| Supp. 34 bundle width, strategy III, 49.2 nm | Strategy III data mean 34.2 nm; 49.2 is close to strategy II (47.3) |
| In-situ compression "n = 5" | The interface and shell columns hold 8 values |
| Fig. 3c labels −1.2 / −1.1 / −0.1 | Data −0.98 / −1.07 / −1.03 |
| Fig. 5e cotton end temperature 16.2 °C, ΔT 5.1 °C | 15.7 °C, ΔT 4.5 °C |
| Fig. 5h "equilibration" times 80.7 / 45.5 s | Not defined in the paper; t99 = **78.1 / 42.3 s** are the closest |
| Rg highly protonated 6.56 nm | 6.32 nm (−3.7 %) |

### Method-dependent

- **Fibre modulus.** The curves have no straight initial region. E depends on the strain window: for example DR 1.7 gives 4.6 GPa over 0.04–0.63 %. The paper does not state its window, so report the window together with E (option `modulus_range`).
- **Yarn modulus.** 36.6 cN/dtex over 0–1 % against the paper's 33.1, depending on the window.

## 5. Paper 7 (cellular aramid aerogel fibres)

### Agree

- UTS and elongation: HPAFs 57.14 MPa / 27.51 %, CAF-6DBH 60.52 / 31.88, CAF-14DBH 74.61 / 38.37, no-shell control 22.22 MPa.
- Modulus: HPAFs 0.780 GPa, CAF-14DBH 0.32–0.35 GPa.
- TGA: residue at 700 °C 45.35 % (paper 45 %); DTG peak 571.3 °C against the instrument's own 572.5 °C.
- λ against humidity 28.36 / 29.74 mW m⁻¹ K⁻¹; heat-flux medians 69.1 / 65.5 against 69.3 / 66.4.
- HPAF bending 350.6 kPa; cyclic bending about 39.9 kPa (paper 38) and compression 42.5 kPa (paper 42).
- Π from the tabulated FWHM (29.7 / 11.4 / 55.1 %).
- Gel time 352.2 s (Fig. 3a).
- BET (AeroLab only, no value in the paper): CAF-10DBH 166 m² g⁻¹ (C = 93); HPAFs 200 m² g⁻¹ (C = 117).

### Problems in the paper, or not reproducible

| Statement in the paper | What the raw data give |
|---|---|
| T5 % = 546 °C | 512.5 °C (first point) or 519.9 °C (dry basis). AeroLab's ISO extrapolated onset is **545.4 °C**, so the paper probably reported the tangent onset under the label T5 %. |
| CAF-6DBH E = 0.57 GPa | No window on the curve exceeds 0.445 GPa |
| CAF-10DBH E = 0.50 GPa | 0.35–0.43 GPa (0.63 only over 0–0.5 %) |
| CAF-14DBH bending 35.4 kPa | Fig. 4b data maximum 44.5 kPa |
| Fig. 5e "127.2 vs 133.5–147.5 °C" | At 10 min: 120.7 / 134.0 / 128.2 / 147.5 °C. Not reproduced exactly. |
| FWHM HS 126.5°, CS 159.5° (Supp. 8c) | The HS and CS profiles are almost flat: the peak is about 10–20 % above the background and of the order of the noise. The direct FWHM is 66 ± 13° (HS) and 24 ± 34° (CS); the Gaussian fit gives 83° and 38–300°. **The data cannot support these widths or a ranking between them.** AeroLab flags both. |
| FWHM LS 80.75° | 88 ± 5° direct (10° averaging), 91° Gaussian fit. Consistent within about 2 SE. |

## 6. Wider validation: certified references, open datasets and known answers

### 6.1 Certified and open reference data

The data are in `validation_data/` (git-ignored; each folder has a `SOURCE.md` with DOI, licence and the published values). Tests: `tests/test_online_reference_data.py`.

| Dataset | Analyser | Reference | AeroLab | Verdict |
|---|---|---|---|---|
| NIST StRD Norris (linear) | k vs density fit | B1 = 1.00211681802045 | 1.0021168180204547 | Agree (1e-15) |
| NIST StRD Pontius (quadratic) | polynomial fit | certified B0–B2 | equal to 1e-12 | Agree |
| NIST StRD Misra1a, BoxBOD | Kelvin–Voigt creep model | certified b1, b2, RSS | equal to 1e-8 / 7e-6 | Agree |
| BAM-P114/115/116 TiO₂, N₂ | BET | 24–25 / 140–154 / 305–345 m²/g | 24.67 / 150.3 / 333.3 | Agree |
| BAM-P114/115/116 TiO₂, Ar | BET, adsorptive Ar | 20 / 129–135 / 300–310 m²/g | 20.0 / 130.9 / 309.4 | Agree (needed the new gas option) |
| BAM-P109 microporous carbon, N₂ / Ar | BET, low-pressure range | 1372–1420 / 1379 m²/g | 1373.5 / 1379.4 | Agree |
| Polycarbonate, 5 strain rates (Zenodo 20764865) | stress–strain | UTS, break strain | within 1 % / 12 % | Agree |
| Polycarbonate modulus | stress–strain | 2.2–2.4 GPa | 2.0–2.76 GPa | Method-dependent (fit window; AeroLab flags it) |
| Ethylene vitrimer DSC, 10 traces (Zenodo 8008831) | DSC | Tm 43.5–64.1 °C | within 0.5 °C | Agree |
| Ethylene vitrimer ΔHm | DSC | ~87–112 J/g | depends on limits | Method-dependent (integration limits) |
| S960 steel, UD90 carbon/epoxy S–N (Zenodo 13968892, 17578380) | Basquin | ASTM E739 regression | equal to 1e-9 | Agree |
| PBT creep, 16.7 and 22.2 MPa (Zenodo 7284165) | creep models | global optimum | equal | Agree |
| PBT creep, 11.1 MPa | Burgers | RSS 1.715e-9 | was 2.497e-9, now 1.715e-9 | **Software problem, fixed** |

No open raw data with published values were found for TGA, Herschel–Bulkley, G′/G″ crossover, azimuthal profiles or heating transients; the known-answer sweep covers them.

### 6.2 Known-answer sweep

`tests/test_known_truth_sweep.py` draws random true parameters over wide physical ranges for every analyser, builds the curve from the textbook equation, adds 0, 0.5 or 2 % noise (40 cases each), and checks the recovered values against tolerances derived from the noise (4.5 standard errors). It also runs 127 edge cases (few points, NaN, unsorted, reversed, duplicated, zero or negative values): each must give the right answer or a clear error.

Defects it found, all fixed: creep/relaxation premature convergence; DSC smoothing window wider than the peak (ΔH up to +9.5 %); Hermans floor bias (f 0.49 for 0.98); thermal point accepted NaN.

Known limitations, kept and reported as expected failures with their reason:
- **Hermans f** of a very narrow peak at 0.5–2 % noise: the sinα weighting makes f sensitive to the noise of the floor (4 of 120 noisy cases). This is a statistical limit, not a bias.
- **TGA** at 2 % noise (0.4–1.9 wt % scatter, far above instrument noise): noise spikes are counted as DTG peaks and steps. All 0.5 % cases pass.
- **Modulus** at 2 % noise: the automatic window picks the steepest stretch, which biases E high by about 0.4 standard errors on average.
- **Permanent set** on concave unloading curves: the load approaches zero tangentially, so the zero-load strain is ill-defined under noise (median error 21 % at 0.5 % noise). Any zero-crossing rule shares this.

## 7. Running the checks

```
set AEROLAB_PUBLISHED_DATA=E:\Aramid
python -m pytest tests/test_published_data.py tests/test_fibre_analysis.py -q
python -m pytest tests/test_online_reference_data.py -q      # needs validation_data/
python -m pytest tests/test_known_truth_sweep.py -q -rx      # about 5 minutes
```
