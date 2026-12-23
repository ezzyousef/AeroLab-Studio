import math

import numpy as np
import pytest

from aerolab.core.fibre_analysis import (analyze_azimuthal_profile, analyze_temperature_transient,
                                         fit_viscosity_curve)


# ---------------------------------------------------------------- viscosity
def _cross_data(noise=0.0):
    g = np.logspace(-2, 3, 40)
    eta = 0.05 + (3.5 - 0.05) / (1 + (2.0 * g) ** 0.7)
    return g, eta


def test_cross_recovery():
    g, eta = _cross_data()
    r = fit_viscosity_curve(g, eta)
    assert r.kind == "viscosity_curve"
    assert r.value("Zero-shear viscosity η0") == pytest.approx(3.5, rel=0.01)
    assert r.value("Best model") in (0.0, 1.0)
    # The true curve is still 6 % below η0 at the lowest rate, so no plateau was measured.
    assert r.value("Newtonian plateau reached") == 0.0
    assert r.value("R² (log viscosity)") > 0.999
    assert set(r.curves) == {"data", "fit"}


def test_plateau_flag_and_model_free_plateau():
    g = np.logspace(-2, 3, 40)
    eta = 0.05 + (3.5 - 0.05) / (1 + (0.2 * g) ** 0.7)      # within 1.3 % of η0 at the lowest rate
    r = fit_viscosity_curve(g, eta)
    assert r.value("Newtonian plateau reached") == 1.0
    # Model-free: the mean of the leading points within ±5 % of the first three.
    lead = eta[np.abs(eta / np.median(eta[:3]) - 1) <= 0.05]
    assert r.value("Low-rate plateau viscosity") == pytest.approx(lead.mean(), rel=1e-9)
    assert r.value("Zero-shear viscosity η0") == pytest.approx(3.5, rel=0.01)


def test_cross_explicit_model_params():
    g, eta = _cross_data()
    r = fit_viscosity_curve(g, eta, model="Cross")
    assert r.value("Best model") == 0.0
    assert r.value("Time constant λ") == pytest.approx(2.0, rel=0.02)
    assert r.value("Shear-thinning index") == pytest.approx(0.7, rel=0.02)
    assert r.value("Infinite-shear viscosity η∞") == pytest.approx(0.05, rel=0.05)


def test_power_law_no_plateau():
    g = np.logspace(-1, 2, 30)
    eta = 8.0 * g ** (0.4 - 1.0)
    r = fit_viscosity_curve(g, eta, model="Power law")
    assert math.isnan(r.value("Zero-shear viscosity η0"))
    assert r.value("Shear-thinning index") == pytest.approx(0.4, abs=1e-3)
    assert r.value("Newtonian plateau reached") == 0.0
    auto = fit_viscosity_curve(g, eta)
    eta0 = auto.value("Zero-shear viscosity η0")
    note = [m.note for m in auto.metrics if m.name == "Zero-shear viscosity η0"][0]
    assert math.isnan(eta0) or "extrapolated" in note


def test_viscosity_bad_input():
    with pytest.raises(ValueError):
        fit_viscosity_curve([1, 2, 3], [1, 1, 1])
    with pytest.raises(ValueError):
        fit_viscosity_curve(np.logspace(0, 2, 10), -np.ones(10))
    with pytest.raises(ValueError):
        fit_viscosity_curve([1, 2], [1, 2, 3])
    with pytest.raises(ValueError):
        fit_viscosity_curve(*_cross_data(), model="nonsense")


# ---------------------------------------------------------------- transient
def test_heating_transient():
    t = np.arange(0, 300.0001, 0.05)
    T = 20 + 30 * (1 - np.exp(-t / 25))
    r = analyze_temperature_transient(t, T, np.full_like(t, 100.0), at_time=50)
    assert r.kind == "temperature_transient"
    assert r.value("Time constant τ (exponential fit)") == pytest.approx(25, rel=0.01)
    assert r.value("t63") == pytest.approx(25, abs=0.5)
    assert r.value("t90") == pytest.approx(25 * math.log(10), abs=0.5)
    assert r.value("t95") == pytest.approx(25 * math.log(20), abs=0.5)
    assert r.value("t99") == pytest.approx(25 * math.log(100), abs=0.5)
    assert r.value("Steady-state temperature") == pytest.approx(50, abs=0.05)
    assert r.value("ΔT to reference") == pytest.approx(50, abs=0.05)
    assert r.value("Steady-state reference temperature") == pytest.approx(100)
    assert r.value("Temperature at 50 s") == pytest.approx(20 + 30 * (1 - math.exp(-2)), abs=1e-3)
    assert r.value("R² (exponential fit)") > 0.9999
    assert {"data", "reference", "exponential fit"} <= set(r.curves)
    tau = [m for m in r.metrics if m.name.startswith("Time constant")][0]
    assert tau.se is not None and tau.se < 0.5


def test_cooling_transient():
    t = np.arange(0, 300.0001, 0.05)
    T = 30 + 40 * np.exp(-t / 25)
    r = analyze_temperature_transient(t, T)
    assert r.value("Temperature change") < -30
    assert r.value("t63") == pytest.approx(25, abs=0.5)
    assert r.value("t90") == pytest.approx(25 * math.log(10), abs=0.5)
    assert r.value("Steady-state temperature") == pytest.approx(30, abs=0.05)
    assert r.value("Time constant τ (exponential fit)") == pytest.approx(25, rel=0.01)


def test_transient_not_steady_warns_and_bad_input():
    t = np.linspace(0, 100, 500)
    r = analyze_temperature_transient(t, 20 + 0.5 * t)
    note = [m.note for m in r.metrics if m.name == "Steady-state temperature"][0]
    assert "WARNING" in note
    with pytest.raises(ValueError):
        analyze_temperature_transient([0, 1, 2], [1, 2, 3])
    with pytest.raises(ValueError):
        analyze_temperature_transient(t, t[:-1])
    with pytest.raises(ValueError):
        analyze_temperature_transient(t, t, reference=t[:-1])


# ---------------------------------------------------------------- azimuthal
def _two_peaks(c1, c2, sigma, base=10.0, amp=100.0):
    phi = np.arange(0, 360, 0.5)

    def g(c):
        d = (phi - c + 180) % 360 - 180
        return np.exp(-d ** 2 / (2 * sigma ** 2))
    return phi, base + amp * (g(c1) + g(c2))


def test_fwhm_and_pi():
    phi, I = _two_peaks(90, 270, 15)
    r = analyze_azimuthal_profile(phi, I)
    expect = 2 * math.sqrt(2 * math.log(2)) * 15
    assert r.value("FWHM") == pytest.approx(expect, abs=0.3)
    assert r.value("Degree of orientation Π") == pytest.approx((180 - expect) / 180 * 100, abs=0.2)
    assert r.value("Peak position") in (90.0, 270.0)
    assert set(r.curves) == {"profile", "half maximum"}


def test_fwhm_wraps_around_zero():
    phi, I = _two_peaks(0, 180, 15)
    r = analyze_azimuthal_profile(phi, I, reflection="meridional")
    assert r.value("FWHM") == pytest.approx(2 * math.sqrt(2 * math.log(2)) * 15, abs=0.3)


def test_hermans_equatorial_sharp():
    phi, I = _two_peaks(90, 270, 1.0)
    r = analyze_azimuthal_profile(phi, I)
    assert r.value("Hermans orientation factor f") > 0.99


def test_hermans_flat_is_isotropic():
    phi = np.arange(0, 360, 0.5)
    r = analyze_azimuthal_profile(phi, np.full_like(phi, 10.0))
    assert abs(r.value("Hermans orientation factor f")) < 0.02
    assert math.isnan(r.value("FWHM"))


def test_hermans_meridional_sharp():
    phi, I = _two_peaks(0, 180, 1.0)
    r = analyze_azimuthal_profile(phi, I, reflection="meridional")
    assert r.value("Hermans orientation factor f") > 0.99


def test_broad_peak_fwhm_nan():
    phi = np.arange(0, 360, 1.0)
    I = 1000 + 1 * np.cos(np.radians(phi))
    r = analyze_azimuthal_profile(phi, I, subtract_baseline=False)
    assert math.isnan(r.value("FWHM"))


def test_azimuthal_bad_input():
    with pytest.raises(ValueError):
        analyze_azimuthal_profile([0, 1, 2], [1, 2, 3])
    with pytest.raises(ValueError):
        analyze_azimuthal_profile(np.arange(20.0), np.ones(19))
    with pytest.raises(ValueError):
        analyze_azimuthal_profile(np.arange(0, 360, 1.0), np.ones(360), reflection="diagonal")
