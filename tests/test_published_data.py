"""The analysers against published source data of aramid aerogel fibres.

The workbooks are the journals' own source-data files and are not copied into this
repository (their licences restrict redistribution). The tests read them from
AEROLAB_PUBLISHED_DATA (default E:\\Aramid) and are skipped when they are absent.

Each expected value is a number printed in the paper and reproduced from its raw curve,
or, where the paper's number cannot be reproduced, the value its own raw data gives
(those cases are named in docs/PUBLISHED_DATA_VALIDATION.md).
"""
from __future__ import annotations

import os
from pathlib import Path

import numpy as np
import pytest

openpyxl = pytest.importorskip("openpyxl")

from aerolab.core import curves as C  # noqa: E402

ROOT = Path(os.environ.get("AEROLAB_PUBLISHED_DATA", r"E:\Aramid"))
P2 = ROOT / "2" / "41467_2025_57646_MOESM8_ESM.xlsx"
P4 = ROOT / "4 important one" / "41467_2026_69790_MOESM11_ESM.xlsx"
P7 = ROOT / "7" / "41467_2026_71723_MOESM5_ESM.xlsx"

_books: dict[Path, object] = {}


def _rows(path: Path, sheet: str) -> list[tuple]:
    if not path.exists():
        pytest.skip(f"published source data not found: {path}")
    if path not in _books:
        _books[path] = openpyxl.load_workbook(path, read_only=True, data_only=True)
    for ws in _books[path].worksheets:
        if ws.title.strip() == sheet:
            return [tuple(r) for r in ws.iter_rows(values_only=True)]
    raise KeyError(sheet)


def _xy(rows, jx: int, jy: int) -> tuple[np.ndarray, np.ndarray]:
    def num(v):
        return float(v) if isinstance(v, (int, float)) else np.nan
    x = np.array([num(r[jx]) if jx < len(r) else np.nan for r in rows])
    y = np.array([num(r[jy]) if jy < len(r) else np.nan for r in rows])
    ok = np.isfinite(x) & np.isfinite(y)
    return x[ok], y[ok]


def _note(result, name: str) -> str:
    return next(m.note for m in result.metrics if m.name == name)


# ------------------------------------------------------------------ tensile
@pytest.mark.parametrize("col, uts, eab", [
    (0, 30.39, 20.92), (6, 61.91, 19.2), (14, 111.2, 6.956)])
def test_draft_ratio_curves_match_their_replicate_means(col, uts, eab):
    """Xiao et al. 2026, Supp. Fig. 49e against the n = 9 means of Supp. Fig. 50a."""
    x, y = _xy(_rows(P4, "Supplementary Fig. 49e"), col, col + 1)
    r = C.analyze_stress_strain(x, y)
    assert r.value("Ultimate tensile strength") == pytest.approx(uts, rel=0.08)
    assert r.value("Elongation at break") == pytest.approx(eab, rel=0.16)


def test_gradient_fibre_initial_modulus_is_taken_from_the_start_of_the_curve():
    """Fu et al. 2025, Fig. 3a: 29.5 MPa, 39.2 %, 5.7 MJ/m³ and E = 81.9 MPa.

    The automatic search used to choose a straight stretch at 10.7–12.4 % strain (73 MPa)."""
    x, y = _xy(_rows(P2, "Sheet1")[1:], 4, 5)
    r = C.analyze_stress_strain(x, y)
    assert r.value("Ultimate tensile strength") == pytest.approx(29.5, rel=0.01)
    assert r.value("Elongation at break") == pytest.approx(39.2, rel=0.01)
    assert r.value("Toughness") == pytest.approx(5.7, rel=0.01)
    assert r.value("Young's modulus") == pytest.approx(81.9, rel=0.03)
    assert r.meta["modulus_window"][1] < 10.0


def test_skin_core_fibre_matches_the_paper():
    x, y = _xy(_rows(P2, "Sheet1")[1:], 2, 3)
    r = C.analyze_stress_strain(x, y)
    assert r.value("Ultimate tensile strength") == pytest.approx(10.9, rel=0.01)
    assert r.value("Toughness") == pytest.approx(1.06, rel=0.01)
    assert r.value("Young's modulus") == pytest.approx(112.74, rel=0.03)


def test_fixed_modulus_window_is_honoured():
    x, y = _xy(_rows(P2, "Sheet1")[1:], 4, 5)
    r = C.analyze_stress_strain(x, y, modulus_range=(0.0, 2.0))
    assert r.meta["modulus_window"] == (0.0, 2.0)
    with pytest.raises(ValueError):
        C.analyze_stress_strain(x, y, modulus_range=(2.0, 1.0))


def test_yarn_load_strain_and_tenacity():
    """Supp. Fig. 12: 12.4 N maximum load, 16.2 % elongation, 2.0 cN/dtex."""
    from aerolab.core.equations import REGISTRY as E
    x, F = _xy(_rows(P4, "Supplementary Fig. 12b"), 0, 1)
    r = C.analyze_stress_strain(x, F, offset_yield=0)
    assert r.value("Ultimate tensile strength") == pytest.approx(12.4, abs=0.05)
    assert r.value("Elongation at break") == pytest.approx(16.2, abs=0.1)
    assert float(E["tenacity_from_load"].compute(F=12.4, Tt=620.0)) == pytest.approx(2.0)


# ------------------------------------------------------------------ TGA
def test_tga_onset_ignores_an_isothermal_start():
    """Supp. Fig. 70b starts with a hold at 25.4 °C where the logged temperature jitters by
    hundredths of a degree. dw/dT across that jitter put the 'onset' at 28 °C; the paper
    reports decomposition above 500 °C."""
    T, w = _xy(_rows(P4, "Supplementary Fig. 70b"), 0, 1)
    r = C.analyze_tga(T, w)
    assert 480.0 < r.value("Onset temperature") < 530.0
    assert r.value("DTG peak 1") > 100.0 or r.value("DTG peak 2") > 500.0
    peaks = [m.value for m in r.metrics if m.name.startswith("DTG peak")]
    assert all(p > 30.0 for p in peaks)


def test_tga_dtg_agrees_with_the_instrument():
    """Paper 7, Supp. Fig. 15a carries the instrument's own DTG column (peak 572.5 °C) and
    a 45 % char at 700 °C."""
    rows = _rows(P7, "Supp Fig. 15a")
    T, w = _xy(rows, 0, 1)
    _, dtg = _xy(rows, 0, 2)
    r = C.analyze_tga(T, w)
    peaks = [m.value for m in r.metrics if m.name.startswith("DTG peak")]
    inst = float(T[np.argmax(np.abs(dtg))])
    assert min(abs(p - inst) for p in peaks) < 3.0
    assert float(np.interp(700.0, T, w)) == pytest.approx(45.0, abs=0.5)
    assert 520.0 < r.value("Onset temperature") < 570.0


# ------------------------------------------------------------------ cyclic
def test_permanent_set_is_where_the_load_reaches_zero_not_the_crosshead_limit():
    """Supp. Fig. 51d, 36.4 MPa level: the crosshead returns to 0.56 % strain every cycle
    while the stress goes through zero well before that. The old rule reported the
    crosshead limit (0.562 % in every cycle)."""
    rows = _rows(P4, "Supplementary Fig. 51d")
    x, y = _xy(rows[2:], 3, 4)
    r = C.analyze_cyclic_tension(x, y)
    per = r.meta["per_cycle"]
    assert r.value("Cycles detected") == 68            # what the exported rows hold
    assert per[0]["slack"]
    assert r.value("Permanent set, cycle 1") > 0.8
    assert r.value("Permanent set, last cycle") > r.value("Permanent set, cycle 1")


def test_cycle_count_matches_the_exported_rows():
    """The sheet note says 150 cycles; its 18.5 MPa column actually holds 175."""
    x, y = _xy(_rows(P4, "Supplementary Fig. 51d")[2:], 0, 1)
    assert C.analyze_cyclic_tension(x, y).value("Cycles detected") == 175


# ------------------------------------------------------------------ rheology
def test_gel_time_from_a_time_sweep():
    """Paper 7, Fig. 3a: a sol (G″ > G′) that gels; G′ overtakes G″ at about 352 s."""
    rows = _rows(P7, "Fig.3a")
    t, gp = _xy(rows, 0, 1)
    _, gpp = _xy(rows, 0, 2)
    r = C.find_moduli_crossover(t, gp, gpp, x_label="Time", x_unit="s")
    assert r.value("Flow point (G′ = G″)") == pytest.approx(352.2, abs=2.0)
    assert r.value("Solid-like") == 0.0


@pytest.mark.parametrize("col, eta0, plateau", [(4, 3.6, 3.43), (6, None, 16.6)])
def test_dope_zero_shear_viscosity(col, eta0, plateau):
    """Paper 4, Supp. Fig. 8b. 2.0 wt% reaches a plateau (η0 ≈ 3.4–3.6 Pa·s). At 2.5 wt% the
    measured plateau is 16.6 Pa·s; the text's 31.3 Pa·s is not in the data, and a model η0
    above the plateau must be flagged as an extrapolation."""
    from aerolab.core import fibre_analysis as FA
    x, y = _xy(_rows(P4, "Supplementary Fig. 8b")[2:], col, col + 1)
    r = FA.fit_viscosity_curve(x, y)
    assert r.value("Low-rate plateau viscosity") == pytest.approx(plateau, rel=0.02)
    if eta0 is not None:
        assert r.value("Zero-shear viscosity η0") == pytest.approx(eta0, rel=0.03)
        assert r.value("Newtonian plateau reached") == 1.0
    else:
        assert r.value("Newtonian plateau reached") == 0.0
        assert "extrapolated" in _note(r, "Zero-shear viscosity η0")
        assert r.value("Zero-shear viscosity η0") < 25.0


@pytest.mark.parametrize("col, t99, start", [(0, 78.1, 2.43), (2, 42.3, 6.05)])
def test_on_body_warming_transient(col, t99, start):
    """Paper 4, Fig. 5h. The paper's 80.7 s / 45.5 s "equilibration" times are undefined; t99 of
    the exported curves is 78.1 s / 42.3 s, and the start value must ignore the contact jump."""
    from aerolab.core import fibre_analysis as FA
    t, y = _xy(_rows(P4, "Figure 5h")[2:], col, col + 1)
    r = FA.analyze_temperature_transient(t, y)
    assert r.value("t99") == pytest.approx(t99, abs=0.5)
    assert r.value("Initial temperature") == pytest.approx(start, abs=0.05)


def test_azimuthal_orientation_of_cellular_fibres():
    """Paper 7, Supp. Fig. 8b/c. LS has clear equatorial peaks (paper FWHM 80.75°; the data give
    88 ± 5° direct and 91° Gaussian). HS and CS are almost flat, so their widths (paper 126.5° and
    159.5°) are noise-dominated and must carry a warning."""
    from aerolab.core import fibre_analysis as FA
    rows = _rows(P7, "Supp Fig. 8b")[3:]
    a, i = _xy(rows, 4, 5)
    ls = FA.analyze_azimuthal_profile(a, i, smoothing_deg=10)
    assert abs(ls.value("FWHM") - 80.75) < 2.5 * ls.value("FWHM standard error")
    assert ls.value("FWHM (Gaussian fit)") == pytest.approx(90.7, abs=1.0)
    for col in (0, 2):
        a, i = _xy(rows, col, col + 1)
        r = FA.analyze_azimuthal_profile(a, i, smoothing_deg=10)
        assert "WARNING" in _note(r, "FWHM")
