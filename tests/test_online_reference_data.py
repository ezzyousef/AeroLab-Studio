"""The analysers against openly licensed reference data downloaded from NIST and from data
repositories (Zenodo). Nothing is copied into the repository: each test reads
validation_data/<name>/ and is skipped when that folder is absent.

Expected values are the certified (NIST StRD, BAM certificates) or the published numbers
(tensile table, DSC melting temperatures of the paper). Each folder has a SOURCE.md with the
DOI/URL, licence and the exact table/figure the value comes from.
"""
from __future__ import annotations

import csv
import glob
from pathlib import Path

import numpy as np
import pytest

from aerolab.core import curves as C
from aerolab.core import materials as M
from aerolab.core import mechanics as Me

VD = Path(__file__).resolve().parents[1] / "validation_data"


def _need(name: str) -> Path:
    p = VD / name
    if not p.is_dir() or not any(p.iterdir()):
        pytest.skip(f"validation_data/{name} is not present")
    return p


# ------------------------------------------------------------------ NIST StRD
def _strd(name: str, start: int = 61):
    lines = (_need("nist_strd") / f"{name}.dat").read_text().splitlines()
    a = np.array([[float(v) for v in ln.split()] for ln in lines[start - 1:] if ln.strip()])
    return a[:, 0], a[:, 1]          # y, x


def test_nist_norris_linear_certified():
    y, x = _strd("Norris")
    r = M.fit_k_vs_density(x, y)
    slope = next(m.value for m in r.metrics if m.name == "k slope (linear)")
    assert slope == pytest.approx(1.00211681802045, rel=1e-12)


def test_nist_pontius_quadratic_certified():
    y, x = _strd("Pontius")
    b2, b1, b0 = M.fit_k_vs_density(x, y).meta["quadratic"]
    assert b0 == pytest.approx(0.673565789473684e-3, rel=1e-8)
    assert b1 == pytest.approx(0.732059160401003e-6, rel=1e-8)
    assert b2 == pytest.approx(-0.316081871345029e-14, rel=1e-8)


def test_nist_misra1a_exponential_certified():
    """y = b1 (1 - exp(-b2 x)) is the Kelvin-Voigt creep law with J_inf = b1, tau = 1/b2."""
    y, x = _strd("Misra1a")
    f = Me.fit_creep(x, y, ["Kelvin–Voigt"])[0]
    assert f.params["J_inf"] == pytest.approx(2.3894212918e2, rel=1e-6)
    assert 1.0 / f.params["tau"] == pytest.approx(5.5015643181e-4, rel=1e-6)
    assert f.errors["J_inf"] == pytest.approx(2.7070075241, rel=1e-5)
    assert f.rss == pytest.approx(1.2455138894e-1, rel=1e-6)


def test_nist_boxbod_exponential_certified_higher_difficulty():
    y, x = _strd("BoxBOD")
    f = Me.fit_creep(x, y, ["Kelvin–Voigt"])[0]
    assert f.params["J_inf"] == pytest.approx(2.1380940889e2, rel=1e-4)
    assert 1.0 / f.params["tau"] == pytest.approx(5.4723748542e-1, rel=1e-4)
    assert f.rss == pytest.approx(1.1680088766e3, rel=1e-6)


# ------------------------------------------------------------------ BAM certified BET (AIF files)
def _aif_adsorption(path: Path):
    cols, rows, inloop, names = None, [], False, []
    for ln in path.read_text(encoding="utf-8", errors="replace").splitlines():
        s = ln.strip()
        if s == "loop_":
            inloop, names = True, []
            continue
        if inloop and s.startswith("_"):
            names.append(s)
            continue
        if inloop and s and not s.startswith("_") and names and names[0] == "_adsorp_pressure":
            try:
                rows.append([float(v) for v in s.split()])
            except ValueError:
                pass
        elif s.startswith("_"):
            inloop = False
    a = np.array(rows)
    return a[:, 0] / a[:, 1], a[:, 2]


def _bet(folder, fname, rng, auto=False, gas="N2 (77 K)"):
    x, v = _aif_adsorption(_need(folder) / fname)
    r = C.analyze_sorption_bet(x, v, bet_range=rng, auto_range=auto, adsorptive=gas)
    return next(m.value for m in r.metrics if m.name == "BET surface area")


AR = "Ar (87 K)"      # 0.142 nm2, as recommended in the BAM data description


@pytest.mark.parametrize("folder, fname, lo, hi", [
    ("bam_p114", "BAM-P114_N2-106.aif", 24, 25),
    ("bam_p115", "BAM-P115_N2-2289.aif", 140, 154),
    ("bam_p116", "BAM-P116_N2-107.aif", 305, 345),
])
def test_bam_titania_nitrogen_bet_inside_certified_range(folder, fname, lo, hi):
    assert lo <= _bet(folder, fname, (0.05, 0.30)) <= hi


@pytest.mark.parametrize("folder, fname, lo, hi", [
    ("bam_p114", "BAM-P114_Ar-121.aif", 19.5, 20.5),     # certificate value 20
    ("bam_p115", "BAM-P115_Ar-111.aif", 129, 135),
    ("bam_p116", "BAM-P116_Ar-112.aif", 300, 310),
])
def test_bam_titania_argon_bet_inside_certified_range(folder, fname, lo, hi):
    assert lo <= _bet(folder, fname, (0.05, 0.30), gas=AR) <= hi


def test_bam_p109_microporous_carbon_nitrogen():
    assert 1372 <= _bet("bam_p109", "BAM-P109_N2-2376.aif", (0.005, 0.1), auto=True) <= 1420


def test_bam_p109_microporous_carbon_argon():
    a = _bet("bam_p109", "BAM-P109_Ar-3089.aif", (0.01, 0.1), auto=True, gas=AR)
    assert a == pytest.approx(1379, rel=0.02)


def test_bam_p109_default_range_is_refused_for_type_I_isotherm():
    """The default 0.05-0.30 window is not valid for a microporous carbon: refusing is right."""
    x, v = _aif_adsorption(_need("bam_p109") / "BAM-P109_N2-2376.aif")
    with pytest.raises(ValueError):
        C.analyze_sorption_bet(x, v)


# ------------------------------------------------------------------ tensile polycarbonate (Zenodo 20764865)
def _pc_curves():
    openpyxl = pytest.importorskip("openpyxl")
    p = _need("tensile_polycarbonate") / "PC_StressStrainCurves.xlsx"
    rows = list(openpyxl.load_workbook(p, read_only=True, data_only=True).worksheets[0].iter_rows(values_only=True))
    out = {}
    for j, lab in enumerate(rows[0][::3]):
        c = 3 * j
        pts = [(r[c + 1], r[c + 2]) for r in rows[2:] if len(r) > c + 2
               and isinstance(r[c + 1], (int, float)) and isinstance(r[c + 2], (int, float))]
        out[lab] = (np.array([q[0] for q in pts]) * 100, np.array([q[1] for q in pts]))
    return out


# rate -> (listed sigma_max values near that rate [MPa], listed rupture strains [mm/mm]); table: DynamicProperties_PC.xlsx
PC_TABLE = {
    "0.001 s-1": ([64.8, 63.7, 61.4, 61.1], [0.71, 0.68, 0.73]),
    "0.1 s-1": ([67.5, 69.3, 66.18, 67.6], [0.70, 0.72]),
    "1 s-1": ([79.3, 78.4, 79.6], [0.43, 0.34, 0.40, 0.44]),
    "10 s-1": ([89.7, 89.1, 95.2], [0.40, 0.395]),
    "100 s-1": ([97.5, 98.4, 98.14], [0.38, 0.377]),
}


@pytest.mark.parametrize("label", list(PC_TABLE))
def test_polycarbonate_strength_and_elongation_match_published_table(label):
    e, s = _pc_curves()[label]
    r = C.analyze_stress_strain(e, s)
    uts = r.value("Ultimate tensile strength")
    eab = r.value("Elongation at break")
    sig, eps = PC_TABLE[label]
    assert min(abs(uts - v) / v for v in sig) < 0.01
    assert min(abs(eab - 100 * v) / (100 * v) for v in eps) < 0.12


@pytest.mark.parametrize("label", list(PC_TABLE))
def test_polycarbonate_modulus_is_in_the_reported_neighbourhood(label):
    """Published E = 2.2-2.4 GPa. Initial-slope moduli of these curves read 2.0-2.8 GPa:
    method-dependent (toe region, machine compliance), so only the band is asserted."""
    e, s = _pc_curves()[label]
    E = C.analyze_stress_strain(e, s).value("Young's modulus") / 1000
    assert 1.8 <= E <= 3.0


# ------------------------------------------------------------------ DSC melting of ethylene vitrimer (Zenodo 8008831)
DSC_TM = {  # heating rate -> published Tm for 1, 2, 5, 10 days of crystallisation (Fig. 4)
    1: (40.0, 41.0, 43.5, 46.0), 5: (44.8, 46.3, 48.5, 52.2), 20: (57.3, 58.4, 61.1, 64.1)}
DSC_FILE = {1: "FigA1a", 5: "FigA1b", 20: "FigA1c"}


def _dsc(rate, j):
    p = _need("dsc_ethylene_vitrimer") / "x" / f"{DSC_FILE[rate]}.csv"
    rows = list(csv.reader(p.open(encoding="latin-1")))[3:]
    pts = [(float(r[2 * j]), float(r[2 * j + 1])) for r in rows if len(r) > 2 * j + 1 and r[2 * j] and r[2 * j + 1]]
    return np.array(pts).T


@pytest.mark.parametrize("rate, j", [(1, 2), (1, 3), (5, 0), (5, 1), (5, 2), (5, 3), (20, 0), (20, 1), (20, 2), (20, 3)])
def test_dsc_melting_temperature_matches_paper_figure_4(rate, j):
    T, q = _dsc(rate, j)
    r = C.analyze_dsc(T, q, heating_rate=rate, endotherm_up=False)
    assert r.value("Endothermic peak (Tm)") == pytest.approx(DSC_TM[rate][j], abs=0.5)


def test_dsc_enthalpy_is_baseline_dependent_not_asserted_tightly():
    """Document the method dependence: ΔH of the 20 °C/min, 5-day trace moves from ~91 to ~167 J/g
    with the integration window (published fusion heat ~107 J/g)."""
    T, q = _dsc(20, 2)
    narrow = C.analyze_dsc(T, q, heating_rate=20, endotherm_up=False, peak_window=(40, 75)).value("Melting enthalpy ΔHm")
    auto = C.analyze_dsc(T, q, heating_rate=20, endotherm_up=False).value("Melting enthalpy ΔHm")
    assert 60 < narrow < 130 and auto > narrow


# ------------------------------------------------------------------ S-N (independent ASTM E739 recomputation)
def _e739(n, s):
    a, b0 = np.polyfit(np.log(s), np.log(2 * n), 1)
    return 1.0 / a, float(np.exp(-b0 / a))


def _xlsx_rows(folder, pattern):
    openpyxl = pytest.importorskip("openpyxl")
    f = glob.glob(str(_need(folder) / pattern))[0]
    return openpyxl.load_workbook(f, read_only=True, data_only=True)


def _num(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


@pytest.mark.parametrize("c0", [2, 10])    # S960 pure, S960 HAZ (columns N, sigma_max, sigma_a)
def test_sn_s960_matches_independent_regression(c0):
    ws = _xlsx_rows("sn_s960_laser_cladding", "*.xlsx").worksheets[0]
    pts = [(r[c0], r[c0 + 2]) for r in ws.iter_rows(values_only=True) if len(r) > c0 + 2 and _num(r[c0]) and _num(r[c0 + 2])]
    n, s = np.array(pts).T
    b, sf = _e739(n, s)
    r = C.fit_sn_basquin(n, s)
    assert r.meta["b"] == pytest.approx(b, rel=1e-9)
    assert r.meta["sigma_f"] == pytest.approx(sf, rel=1e-9)


def test_sn_ud90_matches_independent_regression():
    wb = _xlsx_rows("sn_ud90_carbon_epoxy", "*.xlsx")
    ws = wb["3bC"]
    rows = list(ws.iter_rows(values_only=True))
    thick = rows[1][2]
    pts = [(r[7], r[5] / (r[2] * thick)) for r in rows[4:] if len(r) > 7 and _num(r[7]) and _num(r[5]) and _num(r[2])]
    n, s = np.array(pts).T
    b, sf = _e739(n, s)
    r = C.fit_sn_basquin(n, s)
    assert r.meta["b"] == pytest.approx(b, rel=1e-9)
    assert r.meta["sigma_f"] == pytest.approx(sf, rel=1e-9)


# ------------------------------------------------------------------ creep of PBT (Zenodo 7284165), global-optimum check
@pytest.mark.parametrize("c0, sig", [(5, 16.7), (9, 22.2)])
def test_creep_pbt_findley_and_burgers_reach_the_global_optimum(c0, sig):
    scipy_opt = pytest.importorskip("scipy.optimize")
    ws = _xlsx_rows("creep_pbt_composite", "*.xlsx").worksheets[0]
    rows = list(ws.iter_rows(values_only=True))
    pts = [(r[c0], r[c0 + 1]) for r in rows[1:] if len(r) > c0 + 1 and _num(r[c0]) and _num(r[c0 + 1])]
    t = np.array([p[0] for p in pts]) * 3600.0
    e = np.array([p[1] for p in pts])
    y = e / 100.0 / sig
    fits = {f["name"]: f for f in Me.analyze_creep(t, e, stress_mpa=sig).meta["fits"]}
    sst = float(np.sum((y - y.mean()) ** 2))
    rng = np.random.default_rng(1)
    models = {
        "Findley power law": (lambda p, tt: p[0] + p[1] * tt ** p[2], [0, 0, 1e-3], [1, 1, 1]),
        "Burgers": (lambda p, tt: p[0] + p[1] * (1 - np.exp(-tt / p[2])) + p[3] * tt, [0, 0, 1e-9, 0], [1, 1, 1e9, 1]),
    }
    for name, (fn, lo, hi) in models.items():
        best = np.inf
        for _ in range(60):
            p0 = ([y[0] * rng.uniform(.5, 1.5), rng.uniform(1e-9, 1e-4), rng.uniform(.05, .9)] if name.startswith("F")
                  else [y[0] * rng.uniform(.5, 1.5), (y[-1] - y[0]) * rng.uniform(.1, 1), 10 ** rng.uniform(1, 5),
                        10 ** rng.uniform(-12, -7)])
            try:
                s = scipy_opt.least_squares(lambda p: fn(p, t) - y, p0, bounds=(lo, hi), x_scale="jac", max_nfev=2000)
            except Exception:  # noqa: BLE001
                continue
            best = min(best, 2 * s.cost)
        rss_aerolab = (1 - fits[name]["r2"]) * sst
        assert rss_aerolab <= best * 1.01


# Regression: was a strict xfail before mechanics._fit_models fitted in scaled units (RSS was 46 % too high).
_FIXED = ("software defect: premature convergence of the Burgers fit when compliance is ~1e-4 "
                   "(mechanics.py:276 uses default curve_fit tolerances); AeroLab RSS is 46 % above the global optimum "
                   "and the AIC ranking flips from Burgers to Findley")


def test_creep_pbt_burgers_reaches_the_global_optimum_at_11_MPa():
    scipy_opt = pytest.importorskip("scipy.optimize")
    ws = _xlsx_rows("creep_pbt_composite", "*.xlsx").worksheets[0]
    rows = list(ws.iter_rows(values_only=True))
    c0, sig = 1, 11.1
    pts = [(r[c0], r[c0 + 1]) for r in rows[1:] if len(r) > c0 + 1 and _num(r[c0]) and _num(r[c0 + 1])]
    t = np.array([p[0] for p in pts]) * 3600.0
    e = np.array([p[1] for p in pts])
    y = e / 100.0 / sig
    fn = lambda tt, J0, J1, tau, ei: J0 + J1 * (1 - np.exp(-tt / tau)) + ei * tt  # noqa: E731
    p, _ = scipy_opt.curve_fit(fn, t, y, p0=[4.1e-4, 6e-5, 4.5e4, 5.5e-11], bounds=([0, 0, 1e-12, 0], [np.inf] * 4),
                               maxfev=40000, ftol=1e-15, xtol=1e-15, gtol=1e-15)
    rss_best = float(np.sum((y - fn(t, *p)) ** 2))
    fits = {f["name"]: f for f in Me.analyze_creep(t, e, stress_mpa=sig).meta["fits"]}
    rss_aerolab = (1 - fits["Burgers"]["r2"]) * float(np.sum((y - y.mean()) ** 2))
    assert rss_aerolab <= rss_best * 1.01
