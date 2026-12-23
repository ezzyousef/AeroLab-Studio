"""Fibre-science curve analysers: spinning-dope viscosity, IR temperature transients and
azimuthal orientation profiles.

Same conventions as `curves.py`: numpy in, `AnalysisResult` out, ValueError on bad data,
NaN (with a note) instead of an invented number when a quantity cannot be determined.
"""
from __future__ import annotations

import math
from typing import Sequence

import numpy as np
from scipy import optimize

from .curves import AnalysisResult, Metric, _clean_xy, _interp_crossing, _r2

__all__ = ["fit_viscosity_curve", "analyze_temperature_transient", "analyze_azimuthal_profile",
           "VISCOSITY_MODELS"]

NAN = float("nan")
VISCOSITY_MODELS = ["Cross", "Carreau–Yasuda", "Power law"]


# ---------------------------------------------------------------------------
# A. viscosity curve of a spinning dope
# ---------------------------------------------------------------------------
def _cross(g, eta0, eta_inf, lam, m):
    return eta_inf + (eta0 - eta_inf) / (1.0 + (lam * g) ** m)


def _carreau_yasuda(g, eta0, eta_inf, lam, n, a):
    return eta_inf + (eta0 - eta_inf) * (1.0 + (lam * g) ** a) ** ((n - 1.0) / a)


def _power_law(g, k, n):
    return k * g ** (n - 1.0)


# Parameter vectors used by the optimiser:
#   Cross:  [log10 η0, log10(η∞/η0) (≤ 0), log10 λ, m]
#   CY:     [log10 η0, log10(η∞/η0) (≤ 0), log10 λ, n, a]
#   Power:  [log10 K, n]
# η∞ is tied to η0 through a log ratio so that both stay positive and η∞ ≤ η0.
def _unpack(model: str, p):
    if model == "Cross":
        eta0 = 10 ** p[0]
        return dict(eta0=eta0, eta_inf=eta0 * 10 ** p[1], lam=10 ** p[2], index=float(p[3]))
    if model == "Carreau–Yasuda":
        eta0 = 10 ** p[0]
        return dict(eta0=eta0, eta_inf=eta0 * 10 ** p[1], lam=10 ** p[2], index=float(p[3]), a=float(p[4]))
    return dict(k=10 ** p[0], index=float(p[1]))


def _eval(model: str, p, g):
    q = _unpack(model, p)
    if model == "Cross":
        return _cross(g, q["eta0"], q["eta_inf"], q["lam"], q["index"])
    if model == "Carreau–Yasuda":
        return _carreau_yasuda(g, q["eta0"], q["eta_inf"], q["lam"], q["index"], q["a"])
    return _power_law(g, q["k"], q["index"])


def _fit_one(model: str, g: np.ndarray, eta: np.ndarray):
    """Least-squares fit of log10(η); returns (params, rss, k) or None."""
    ly = np.log10(eta)
    lo_e, hi_e = float(np.log10(eta.min())), float(np.log10(eta.max()))
    lg_mid = float(np.log10(np.sqrt(g.min() * g.max())))
    lg_min, lg_max = float(np.log10(g.min())), float(np.log10(g.max()))

    if model == "Power law":
        lb, ub = [-20.0, -2.0], [20.0, 3.0]
        starts = []
        slope, icpt = np.polyfit(np.log10(g), ly, 1)
        starts.append([icpt, float(np.clip(slope + 1.0, -1.9, 2.9))])
        k = 2

        def resid(p):
            return np.log10(np.maximum(_eval(model, p, g), 1e-300)) - ly
    else:
        if model == "Cross":
            lb = [lo_e - 1.0, -8.0, lg_min - 6.0, 0.02]
            ub = [hi_e + 6.0, 0.0, -lg_min + 6.0 + lg_max, 1.5]
            k = 4
        else:
            lb = [lo_e - 1.0, -8.0, lg_min - 6.0, 0.0, 0.1]
            ub = [hi_e + 6.0, 0.0, -lg_min + 6.0 + lg_max, 1.5, 5.0]
            k = 5
        starts = []
        for d0 in (0.0, 1.0):
            for lam_exp in (-lg_mid, -lg_min, -lg_max):
                for r in (-3.0,):
                    for idx in (0.4, 1.0):
                        s = [hi_e + d0, r, lam_exp, idx]
                        if model != "Cross":
                            s = [hi_e + d0, r, lam_exp, idx, 1.0]
                        starts.append(s)

        def resid(p):
            return np.log10(np.maximum(_eval(model, p, g), 1e-300)) - ly

    best = None
    for s in starts:
        s = np.clip(s, np.array(lb) + 1e-9, np.array(ub) - 1e-9)
        try:
            sol = optimize.least_squares(resid, s, bounds=(lb, ub), x_scale="jac", max_nfev=400)
        except Exception:  # noqa: BLE001
            continue
        rss = float(np.sum(sol.fun ** 2))
        if np.isfinite(rss) and (best is None or rss < best[1]):
            best = (sol.x, rss, k)
    return best


def fit_viscosity_curve(shear_rate: Sequence[float], viscosity: Sequence[float], *,
                        model: str = "auto") -> AnalysisResult:
    """Fit steady-shear viscosity vs shear rate with Cross, Carreau–Yasuda or a power law.

    Fits are done on log10(viscosity) so that every decade counts equally; models are
    compared by AIC = N ln(RSS/N) + 2k on those log residuals.
    """
    if model != "auto" and model not in VISCOSITY_MODELS:
        raise ValueError(f"viscosity curve: model must be 'auto' or one of {VISCOSITY_MODELS}, got {model!r}")
    g, eta = _clean_xy(shear_rate, viscosity, sort=True, name="viscosity curve")
    ok = (g > 0) & (eta > 0)
    g, eta = g[ok], eta[ok]
    if g.size < 5:
        raise ValueError(f"viscosity curve: need at least 5 points with positive shear rate and viscosity, got {g.size}")
    if np.ptp(g) <= 0 or g.max() / g.min() < 3:
        raise ValueError("viscosity curve: shear rates must span at least a factor of 3")

    n_pts = g.size
    ks = {"Cross": 4, "Carreau–Yasuda": 5, "Power law": 2}
    candidates = [m for m in VISCOSITY_MODELS if n_pts > ks[m]] if model == "auto" else [model]
    if model != "auto" and n_pts <= ks[model]:
        raise ValueError(f"viscosity curve: {model} has {ks[model]} parameters and needs more than {ks[model]} points, got {n_pts}")

    fits = {}
    for m in candidates:
        res = _fit_one(m, g, eta)
        if res is not None:
            p, rss, k = res
            aic = n_pts * math.log(max(rss, 1e-30) / n_pts) + 2 * k
            fits[m] = (p, rss, aic)
    if not fits:
        raise ValueError("viscosity curve: no model could be fitted to these data")
    best = min(fits, key=lambda m: fits[m][2]) if model == "auto" else model
    if best not in fits:
        raise ValueError(f"viscosity curve: the {best} fit failed")
    p, rss, aic = fits[best]
    q = _unpack(best, p)

    grid = np.logspace(np.log10(g.min()), np.log10(g.max()), 200)
    fit_grid = _eval(best, p, grid)
    fit_pts = _eval(best, p, g)
    r2 = _r2(np.log10(eta), np.log10(np.maximum(fit_pts, 1e-300)))

    eta_low, g_low = float(eta[0]), float(g[0])
    spread = (float(np.max(eta[:3])) - float(np.min(eta[:3]))) / float(np.min(eta[:3]))
    # Model-free plateau: the leading points that stay within ±5 % of the median of the first three.
    ref = float(np.median(eta[:3]))
    run = int(np.argmax(np.abs(eta / ref - 1.0) > 0.05)) if np.any(np.abs(eta / ref - 1.0) > 0.05) else n_pts
    eta_plateau = float(np.mean(eta[:run])) if run >= 3 else NAN
    # The model's own thinning at the lowest measured rate: η0 / η_model(γ̇_min).
    model_drop = float(q["eta0"] / _eval(best, p, np.array([g_low]))[0]) if best != "Power law" else NAN
    plateau = 1.0 if (spread < 0.05 and math.isfinite(model_drop) and model_drop < 1.05) else 0.0
    at_bound = []
    if best != "Power law":
        if best == "Cross" and (q["index"] <= 0.021 or q["index"] >= 1.499):
            at_bound.append(f"m = {q['index']:.3g}")
        if best == "Carreau–Yasuda":
            if q["index"] <= 1e-3 or q["index"] >= 1.499:
                at_bound.append(f"n = {q['index']:.3g}")
            if q["a"] <= 0.101 or q["a"] >= 4.99:
                at_bound.append(f"a = {q['a']:.3g}")

    aic_text = "; ".join(f"{m} AIC = {fits[m][2]:.1f}" for m in fits)
    how = f"{best} fitted to log10(viscosity) by least squares ({n_pts} points)"
    if best == "Power law":
        eta0 = eta_inf = lam = NAN
        eta0_note = "power-law model has no zero-shear plateau, so η0 is not defined"
        inf_note = "power-law model has no infinite-shear plateau"
        lam_note = "power-law model has no characteristic time"
        ratio = NAN
        idx_name = "n"
        idx_note = f"power-law index n (η = K·γ̇^(n−1)), K = {q['k']:.4g} Pa·sⁿ; n < 1 is shear-thinning"
    else:
        eta0, eta_inf, lam = q["eta0"], q["eta_inf"], q["lam"]
        ratio = eta0 / eta_low
        eta0_note = how
        if ratio > 1.2 or model_drop > 1.1:
            eta0_note += ("; η0 is extrapolated beyond the measured range (the model is still thinning at the "
                          f"lowest rate: η0/η_model = {model_drop:.3g}) — treat it as a model estimate and quote "
                          "the low-rate plateau viscosity if the data are flat")
        if at_bound:
            eta0_note += (f"; WARNING: {', '.join(at_bound)} sits at its fitting bound, so the model shape is not "
                          "constrained by these data; compare with model='Cross'")
        inf_note = how
        if eta_inf < 0.01 * float(eta.min()):
            inf_note += (f"; η∞ is far below the lowest measured viscosity ({eta.min():.3g} Pa·s), "
                         "so it is not resolved by these data")
        lam_note = f"{how}; 1/λ is the shear rate at which thinning begins"
        if best == "Cross":
            idx_name = "m"
            idx_note = "Cross exponent m (0 < m ≤ 1.5); larger m = sharper transition"
        else:
            idx_name = "n"
            idx_note = f"Carreau–Yasuda power-law index n (a = {q['a']:.3g}); n < 1 is shear-thinning"

    metrics = [
        Metric("Zero-shear viscosity η0", eta0, "Pa·s", eta0_note),
        Metric("Infinite-shear viscosity η∞", eta_inf, "Pa·s", inf_note),
        Metric("Time constant λ", lam, "s", lam_note),
        Metric("Shear-thinning index", q["index"], "-", idx_note),
        Metric("Best model", float(VISCOSITY_MODELS.index(best)), "-",
               f"{best} (index {VISCOSITY_MODELS.index(best)} in {VISCOSITY_MODELS}); "
               + ("lowest AIC of: " if model == "auto" else "chosen by user; AIC: ") + aic_text),
        Metric("R² (log viscosity)", r2, "-", "coefficient of determination of log10(η) vs the fitted log10(η)"),
        Metric("Viscosity at lowest measured rate", eta_low, "Pa·s",
               f"measured value at γ̇ = {g_low:.4g} s⁻¹ (lowest rate in the data)"),
        Metric("η0 / viscosity at lowest rate", ratio, "-",
               "fitted η0 divided by the viscosity measured at the lowest rate; close to 1 means a plateau was reached"
               if math.isfinite(ratio) else "not defined for the power-law model"),
        Metric("Low-rate plateau viscosity", eta_plateau, "Pa·s",
               f"model-free: mean of the first {run} points, which stay within ±5 % of the median of the first three"
               if math.isfinite(eta_plateau) else "fewer than three leading points agree within ±5 %: no measured plateau"),
        Metric("Newtonian plateau reached", plateau, "-",
               "1 if the three lowest-rate viscosities differ by < 5 % (observed "
               f"{spread * 100:.1f} %) and the fitted model has thinned by < 5 % at the lowest rate"
               + (f" (observed {(model_drop - 1) * 100:.1f} %)" if math.isfinite(model_drop) else "")
               + ", else 0"),
    ]
    curves = {"data": (g, eta), "fit": (grid, fit_grid)}
    meta = {"model": best, "aic": {m: fits[m][2] for m in fits}, "rss": rss, "params": q, "n_points": n_pts}
    return AnalysisResult("viscosity_curve", metrics, curves, meta)


# ---------------------------------------------------------------------------
# B. temperature transient
# ---------------------------------------------------------------------------
def analyze_temperature_transient(time_s: Sequence[float], temperature: Sequence[float],
                                  reference: Sequence[float] | None = None, *,
                                  steady_fraction: float = 0.05,
                                  at_time: float | None = None) -> AnalysisResult:
    """Characterise a surface-temperature response recorded over time (IR camera)."""
    if not (0 < steady_fraction <= 0.5):
        raise ValueError("temperature transient: steady_fraction must be in (0, 0.5]")
    t = np.asarray(time_s, dtype=float).ravel()
    y = np.asarray(temperature, dtype=float).ravel()
    ref = None
    if reference is not None:
        ref = np.asarray(reference, dtype=float).ravel()
        if ref.size != t.size:
            raise ValueError(f"temperature transient: reference must have the same length as time ({ref.size} vs {t.size})")
    if t.size != y.size:
        raise ValueError(f"temperature transient: time and temperature must have the same length ({t.size} vs {y.size})")
    ok = np.isfinite(t) & np.isfinite(y)
    if ref is not None:
        ok &= np.isfinite(ref)
    t, y = t[ok], y[ok]
    ref = ref[ok] if ref is not None else None
    if t.size < 10:
        raise ValueError(f"temperature transient: need at least 10 valid points, got {t.size}")
    order = np.argsort(t, kind="stable")
    t, y = t[order], y[order]
    ref = ref[order] if ref is not None else None
    span = float(t[-1] - t[0])
    if span <= 0:
        raise ValueError("temperature transient: time must increase over the record")

    # initial value
    n0 = max(3, int(math.ceil(0.01 * t.size)))
    t_init = float(np.mean(y[:n0]))
    # Baseline used for settling fractions: the mean of the first 1 % lags the true start of a
    # fast transient, so a straight line through the first three samples is read at the first one.
    # Only three: on a record that starts flat and then jumps (contact), a longer line would
    # run across the kink.
    if np.ptp(t[:3]) > 0:
        slope0, icpt0 = np.polyfit(t[:3] - t[0], y[:3], 1)
        t_start = float(icpt0)
    else:
        t_start = float(y[0])

    # steady state
    win = t >= (t[-1] - steady_fraction * span)
    if win.sum() < 3:
        win = np.zeros_like(win)
        win[-3:] = True
    t_ss = float(np.mean(y[win]))
    dT = t_ss - t_start
    steady_note = f"mean over the final {steady_fraction * 100:g} % of the time span ({int(win.sum())} points)"
    win_len = float(t[win][-1] - t[win][0])
    if win_len > 0 and abs(t_ss - t_start) > 0:
        s_ss = float(np.polyfit(t[win] - t[win][0], y[win], 1)[0])
        if abs(s_ss) * win_len > 0.01 * abs(t_ss - t_start):
            steady_note += (f"; WARNING: still drifting by {s_ss * win_len:+.3g} °C across this window "
                            "(> 1 % of the total change) — the record may not have reached steady state")

    metrics = [
        Metric("Initial temperature", t_start, "°C",
               "straight line through the first three samples read at the first one; the mean of the first "
               f"{n0} points (1 % of the record) is {t_init:.4g} °C"),
        Metric("Steady-state temperature", t_ss, "°C", steady_note),
        Metric("Temperature change", dT, "°C", "steady-state minus initial temperature (negative when cooling)"),
    ]

    curves: dict[str, tuple[np.ndarray, np.ndarray]] = {"data": (t, y)}
    if ref is not None:
        ref_ss = float(np.mean(ref[win]))
        metrics.append(Metric("Steady-state reference temperature", ref_ss, "°C",
                              "mean of the reference column over the same steady-state window"))
        metrics.append(Metric("ΔT to reference", ref_ss - t_ss, "°C",
                              "reference steady-state minus sample steady-state; positive when the sample sits below the reference"))
        curves["reference"] = (t, ref)

    # settling times
    full = t_ss - t_start
    for frac in (0.63, 0.90, 0.95, 0.99):
        name = f"t{int(round(frac * 100))}"
        if abs(full) < 1e-9:
            metrics.append(Metric(name, NAN, "s", "no temperature change between start and steady state"))
            continue
        level = t_start + frac * full
        tc = _interp_crossing(t, y, level)
        if tc is None:
            metrics.append(Metric(name, NAN, "s", f"curve never reaches {frac * 100:g} % of the change"))
        else:
            metrics.append(Metric(name, tc - float(t[0]), "s",
                                  f"time from the first sample until the curve first reaches {frac * 100:g} % of the change "
                                  "from its start value to steady state (linear interpolation)"))

    # exponential fit
    def expo(tt, t0v, tinf, tau):
        return tinf + (t0v - tinf) * np.exp(-(tt - t[0]) / tau)

    tau_guess = span / 5.0
    t63 = next((m.value for m in metrics if m.name == "t63"), NAN)
    if math.isfinite(t63) and t63 > 0:
        tau_guess = t63
    tau = tau_se = r2 = NAN
    fit_curve = None
    try:
        popt, pcov = optimize.curve_fit(expo, t, y, p0=[t_start, t_ss, tau_guess],
                                        bounds=([-np.inf, -np.inf, span * 1e-6], [np.inf, np.inf, span * 100]),
                                        maxfev=20000)
        tau = float(popt[2])
        tau_se = float(np.sqrt(pcov[2, 2])) if np.all(np.isfinite(pcov)) else None
        fit_curve = expo(t, *popt)
        r2 = _r2(y, fit_curve)
        tau_note = "first-order fit T = T∞ + (T0 − T∞)·exp(−(t − t_first)/τ) to all points (curve_fit)"
        if tau_se is not None:
            tau_note += f"; ± {tau_se:.3g} s (1 SE)"
        else:
            tau_note += "; standard error could not be estimated"
        r2_note = "coefficient of determination of the exponential fit"
        if math.isfinite(r2) and r2 < 0.95:
            r2_note += "; R² < 0.95 — the response is not first-order, so τ is only a rough descriptor"
    except Exception as exc:  # noqa: BLE001
        tau_note = f"exponential fit failed ({exc})"
        r2_note = "exponential fit failed"
    metrics.append(Metric("Time constant τ (exponential fit)", tau, "s", tau_note,
                          se=tau_se if (tau_se is not None and math.isfinite(tau_se)) else None))
    metrics.append(Metric("R² (exponential fit)", r2, "-", r2_note))
    if fit_curve is not None:
        curves["exponential fit"] = (t, fit_curve)

    if at_time is not None:
        at = float(at_time)
        name = f"Temperature at {at:g} s"
        if t[0] <= at <= t[-1]:
            metrics.append(Metric(name, float(np.interp(at, t, y)), "°C", "linear interpolation between samples"))
        else:
            metrics.append(Metric(name, NAN, "°C", f"time is outside the record ({t[0]:g}–{t[-1]:g} s)"))

    return AnalysisResult("temperature_transient", metrics, curves,
                          {"steady_fraction": steady_fraction, "baseline_for_settling": t_start,
                           "n_points": int(t.size)})


# ---------------------------------------------------------------------------
# C. azimuthal orientation profile
# ---------------------------------------------------------------------------
# Bootstrap repeats for the FWHM standard error, and the relative error above which it is flagged.
_BOOT_N = 60
_MAX_FWHM_REL_SE = 0.10


def _walk_half(a: np.ndarray, v: np.ndarray, ip: int, half: float, direction: int):
    """Unwrapped angle of the first half-maximum crossing walking away from the peak, or None."""
    n = a.size
    prev_off = 0.0
    prev_v = float(v[ip])
    for k in range(1, n):
        idx = (ip + direction * k) % n
        off = ((a[idx] - a[ip]) * direction) % 360.0
        if off <= prev_off:           # lapped the circle
            return None
        if off > 180.0:               # beyond ±180° of the peak
            # interpolate to exactly 180° if the crossing lies between the last point and 180°; otherwise none
            return None
        if v[idx] < half:
            frac = (prev_v - half) / (prev_v - float(v[idx]))
            off_c = prev_off + frac * (off - prev_off)
            return float(a[ip] + direction * off_c)
        prev_off, prev_v = off, float(v[idx])
    return None


def _circular_mean(a: np.ndarray, i: np.ndarray, grid: np.ndarray, width: float) -> tuple[np.ndarray, np.ndarray]:
    """Mean intensity of the points within ±width/2 of each grid angle, and how many there were."""
    d = np.abs(np.mod(a[None, :] - grid[:, None] + 180.0, 360.0) - 180.0)
    inside = d <= width / 2.0
    cnt = inside.sum(axis=1)
    tot = (inside * i[None, :]).sum(axis=1)
    with np.errstate(invalid="ignore", divide="ignore"):
        return np.where(cnt > 0, tot / np.maximum(cnt, 1), np.nan), cnt


def _gaussian_fwhm(a: np.ndarray, i: np.ndarray, peak: float, two: bool):
    """FWHM of baseline + Gaussian peak(s) at φc (and φc + 180°) fitted by least squares, or None."""
    def model(p):
        y0, amp, c, w = p
        s = np.exp(-4.0 * math.log(2.0) * (np.mod(a - c + 180.0, 360.0) - 180.0) ** 2 / w ** 2)
        if two:
            s = s + np.exp(-4.0 * math.log(2.0) * (np.mod(a - c, 360.0) - 180.0) ** 2 / w ** 2)
        return y0 + amp * s

    best = None
    for w0 in (20.0, 60.0, 120.0):
        try:
            sol = optimize.least_squares(lambda p: model(p) - i, [float(i.min()), float(np.ptp(i)), peak, w0],
                                         bounds=([-np.inf, 0.0, peak - 90.0, 0.5], [np.inf, np.inf, peak + 90.0, 360.0]))
        except Exception:  # noqa: BLE001
            continue
        if sol.success and (best is None or sol.cost < best.cost):
            best = sol
    if best is None or best.x[1] <= 0 or best.x[3] >= 359.0:
        return None
    return float(best.x[3])


def analyze_azimuthal_profile(angle_deg: Sequence[float], intensity: Sequence[float], *,
                              reflection: str = "equatorial",
                              subtract_baseline: bool = True,
                              smoothing_deg: float = 5.0) -> AnalysisResult:
    """Orientation metrics (FWHM, degree of orientation Π, Hermans f) from I(φ) of one reflection.

    Points are first averaged onto a 1° circular grid with a ±smoothing_deg/2 window, so that one
    noisy point cannot become "the peak" (a profile with several readings per angle otherwise gives
    a FWHM of a few degrees from a single spike). A Gaussian fit gives an independent FWHM, and the
    peak height is compared with the noise of the averaged profile so that a width read from an
    almost flat profile is flagged rather than reported as if it were a measurement.
    """
    if reflection not in ("equatorial", "meridional"):
        raise ValueError("azimuthal profile: reflection must be 'equatorial' or 'meridional'")
    if not (0.0 <= float(smoothing_deg) <= 45.0):
        raise ValueError("azimuthal profile: smoothing must be between 0° and 45°")
    a = np.asarray(angle_deg, dtype=float).ravel()
    i = np.asarray(intensity, dtype=float).ravel()
    if a.size != i.size:
        raise ValueError(f"azimuthal profile: angle and intensity must have the same length ({a.size} vs {i.size})")
    ok = np.isfinite(a) & np.isfinite(i)
    a, i = a[ok], i[ok]
    if a.size < 10:
        raise ValueError(f"azimuthal profile: need at least 10 valid points, got {a.size}")
    a = np.mod(a, 360.0)
    a_raw, i_raw = a, i
    uniq, inv = np.unique(a, return_inverse=True)
    sums = np.bincount(inv, weights=i)
    cnts = np.bincount(inv)
    a, i = uniq, sums / cnts
    if a.size < 10:
        raise ValueError("azimuthal profile: fewer than 10 distinct angles")
    if (a.max() - a.min()) < 90.0 and a.size:
        raise ValueError("azimuthal profile: angles must cover at least 90° of azimuth")
    full_circle = (a.max() - a.min()) >= 270.0

    # Averaged profile used for the peak, the half-maximum crossings and the baseline.
    resid = None
    if smoothing_deg > 0:
        grid = np.arange(0.0, 360.0, 1.0)
        sm, cnt = _circular_mean(a_raw, i_raw, grid, float(smoothing_deg))
        keep = cnt > 0
        a_s, i_s, k_mean = grid[keep], sm[keep], float(np.mean(cnt[keep]))
        smooth_note = f"profile averaged over ±{smoothing_deg / 2:g}° on a 1° grid"
        resid = i_raw - np.interp(a_raw, a_s, i_s, period=360.0)
    else:
        a_s, i_s = a, i
        smooth_note = "no smoothing"
    if a_s.size < 10:
        a_s, i_s = a, i

    base = float(i_s.min()) if subtract_baseline else 0.0
    v = np.clip(i_s - base, 0.0, None)
    base_note = (f"baseline = minimum of the averaged profile ({base:.4g}) subtracted and clipped at 0"
                 if subtract_baseline else "no baseline subtracted")
    v_herm = None

    flat = float(np.ptp(i)) <= 1e-12 * max(abs(float(i.max())), 1.0)
    if flat:
        if float(i.max()) <= 0:
            raise ValueError("azimuthal profile: intensity is zero everywhere")
        v = i_s.copy()    # perfectly flat profile: isotropic, use the raw intensity as weights
        v_herm = i.copy()

    ip = int(np.argmax(v))
    peak = float(a_s[ip])
    vmax = float(v[ip])
    half = vmax / 2.0

    fwhm = pi_val = NAN
    left = right = NAN
    if flat:
        fwhm_note = "profile is perfectly flat: there is no peak, so FWHM is not defined"
    else:
        right = _walk_half(a_s, v, ip, half, +1)
        left = _walk_half(a_s, v, ip, half, -1)
        if right is None or left is None:
            fwhm_note = ("intensity does not fall below half maximum within ±180° of the peak, "
                         "so FWHM cannot be determined")
            left = right = NAN
        else:
            fwhm = right - left
            fwhm_note = (f"width of the main peak at half of its baseline-subtracted height, found by walking "
                         f"both ways round the circular profile with linear interpolation; {smooth_note}; {base_note}")
            pi_val = (180.0 - fwhm) / 180.0 * 100.0
    # Residual bootstrap: put the scatter of the points about the averaged profile back on it at
    # random and measure the width again; the spread of those widths is the FWHM's standard error.
    fwhm_se = NAN
    if math.isfinite(fwhm) and resid is not None and a_s.size == int(np.sum(cnt > 0)) and np.ptp(resid) > 0:
        rng = np.random.default_rng(0)
        base_curve = i_raw - resid
        widths = []
        for _ in range(_BOOT_N):
            yb = base_curve + rng.choice(resid, resid.size, replace=True)
            sb, _c = _circular_mean(a_raw, yb, grid, float(smoothing_deg))
            sb = sb[keep]
            vb = np.clip(sb - (float(sb.min()) if subtract_baseline else 0.0), 0.0, None)
            jb = int(np.argmax(vb))
            r_b = _walk_half(a_s, vb, jb, float(vb[jb]) / 2.0, +1)
            l_b = _walk_half(a_s, vb, jb, float(vb[jb]) / 2.0, -1)
            widths.append(r_b - l_b if (r_b is not None and l_b is not None) else 360.0)
        fwhm_se = float(np.std(widths, ddof=1))
        fwhm_note += f"; ± {fwhm_se:.2g}° (1 SE, residual bootstrap, {_BOOT_N} repeats)"
        if fwhm_se > _MAX_FWHM_REL_SE * fwhm:
            fwhm_note += (f"; WARNING: the standard error is more than {_MAX_FWHM_REL_SE * 100:g} % of the width — "
                          "the profile is too flat or noisy for a reliable FWHM, Π or orientation ranking")

    gauss = None if flat else _gaussian_fwhm(a_raw, i_raw, peak, two=full_circle)
    if gauss is None:
        gauss_note = "Gaussian fit did not converge to a peak narrower than 360°"
        gauss = NAN
    else:
        gauss_note = ("FWHM of y0 + A·exp(−4ln2·Δφ²/w²) fitted to all points"
                      + (", with a second peak 180° away (full-circle profile)" if full_circle else "")
                      + "; compare with the direct FWHM — a large difference means the peak is not Gaussian or is noisy")

    # Hermans orientation factor. The sin(alpha) weighting gives a narrow peak very little weight, so
    # the floor must be known to ~0.1 % of the peak: the minimum of a noisy profile sits ~2 sigma low
    # (f = 0.49 for a true 0.98 at 0.5 % noise in the known-answer sweep). The floor is therefore the
    # plain mean of the raw points more than 2 FWHM from the peak (and from its 180 deg partner), which
    # is unbiased; if too few points lie there, the mean of the lowest 5 % of the averaged profile.
    if v_herm is None:
        base_h, base_h_note = 0.0, "no baseline"
        if subtract_baseline:
            far = np.zeros(a.size, bool)
            if math.isfinite(fwhm):
                d = np.abs(np.mod(a - peak + 90.0, 180.0) - 90.0)    # distance to the peak or its 180 deg partner
                far = d > 2.0 * fwhm
            if far.sum() >= max(10, 0.15 * a.size):
                base_h = float(np.mean(i[far]))
                base_h_note = f"floor = mean of {int(far.sum())} raw points > 2 FWHM from the peak ({base_h:.4g})"
            else:
                k_low = max(3, int(math.ceil(0.05 * i_s.size)))
                base_h = float(np.mean(np.sort(i_s)[:k_low]))
                base_h_note = f"floor = mean of the lowest 5 % of the averaged profile ({base_h:.4g}); no peak-free region"
        v_herm = i - base_h
    else:
        base_h_note = "flat profile"
    axis = (peak + 90.0) if reflection == "equatorial" else peak
    alpha = np.abs(np.mod(a - axis + 90.0, 180.0) - 90.0)   # unsmoothed, so smoothing cannot broaden ⟨cos²⟩
    bins = np.minimum(np.floor(alpha).astype(int), 89)
    cnt = np.bincount(bins, minlength=90)
    ssum = np.bincount(bins, weights=v_herm, minlength=90)
    keep = cnt > 0
    centres = (np.arange(90) + 0.5)[keep]
    mean_i = ssum[keep] / cnt[keep]
    f_val = cos2 = NAN
    if centres.size >= 3:
        ar = np.radians(centres)
        den = float(np.trapezoid(mean_i * np.sin(ar), ar))
        if den > 0:
            num = float(np.trapezoid(mean_i * np.sin(ar) * np.cos(ar) ** 2, ar))
            cos2 = min(max(num / den, 0.0), 1.0)
    if math.isfinite(cos2):
        f_normal = (3.0 * cos2 - 1.0) / 2.0
        if reflection == "equatorial":
            f_val = -2.0 * f_normal
            f_note = ("equatorial reflection converted to the chain axis with f = −2·f(hk0), which assumes "
                      f"cylindrical symmetry about the chain axis; ⟨cos²α⟩ = {cos2:.4f} from 1° bins, "
                      f"fibre axis at {axis % 360:.1f}°; {base_h_note}")
        else:
            f_val = f_normal
            f_note = (f"f = (3⟨cos²α⟩ − 1)/2 with ⟨cos²α⟩ = {cos2:.4f} from 1° bins weighted by sinα, "
                      f"fibre axis at {axis % 360:.1f}°; {base_h_note}")
        if flat:
            f_note += "; flat profile treated as isotropic (raw intensity used)"
    else:
        f_note = "total intensity after baseline subtraction is zero, so ⟨cos²α⟩ cannot be computed"

    metrics = [
        Metric("FWHM", fwhm, "deg", fwhm_note, se=fwhm_se if math.isfinite(fwhm_se) else None),
        Metric("Degree of orientation Π", pi_val, "%",
               "Π = (180° − FWHM)/180° × 100" if math.isfinite(pi_val) else "needs a finite FWHM",
               se=fwhm_se / 1.8 if math.isfinite(fwhm_se) else None),
        Metric("Hermans orientation factor f", f_val, "-", f_note),
        Metric("FWHM (Gaussian fit)", gauss, "deg", gauss_note),
        Metric("FWHM standard error", fwhm_se, "deg",
               f"residual bootstrap ({_BOOT_N} repeats); flagged in the FWHM note when above "
               f"{_MAX_FWHM_REL_SE * 100:g} % of the FWHM" if math.isfinite(fwhm_se)
               else "needs smoothing > 0, a finite FWHM and scatter of the points about the averaged profile"),
        Metric("Peak position", peak, "deg", f"angle of the maximum of the averaged profile ({smooth_note})"),
    ]
    if math.isfinite(left):
        hm = (np.array([left, right]), np.array([half, half]))
    else:
        hm = (np.array([]), np.array([]))
    curves = {"profile": (a_s, v), "half maximum": hm}
    return AnalysisResult("azimuthal_orientation", metrics, curves,
                          {"reflection": reflection, "baseline": base, "fibre_axis_deg": float(axis % 360.0),
                           "cos2_alpha": cos2, "smoothing_deg": float(smoothing_deg), "fwhm_se": fwhm_se})
