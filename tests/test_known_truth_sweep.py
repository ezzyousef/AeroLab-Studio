"""Known-answer sweep: every analyser against many synthetic datasets with a known true answer.

For each analyser a generator draws random true parameters over a wide, physically realistic
range, builds the curve from the textbook equation, adds noise at three levels (0, 0.5 %, 2 %)
with realistic sampling, runs the analyser and compares the recovered numbers with the truth.
There are 40 cases per analyser per noise level (fixed seeds, so a failure names its case and
reproduces), plus hostile-input edge cases that must give either a correct answer or a clear
ValueError - never a silent wrong number.

Tolerance policy (the same everywhere)
--------------------------------------
* Noise-free cases: the analyser must reproduce the truth to a numerical tolerance (1e-6 for
  closed forms and linear fits, 1e-3 relative for iterative optimisers, or a stated
  discretisation limit such as one sample spacing).
* Noisy cases: the tolerance is NOT a fixed percentage. For least-squares fits it is
  4.5 x the standard error that the noise level implies for that particular design
  (parameter covariance from the Jacobian at the true parameters, sigma^2 (J'J)^-1, computed
  here independently of the analyser). 4.5 sigma leaves a chance of failure of about 7e-6 per
  check, so a failure is a defect in the analyser or generator, not bad luck. For
  peak/crossing estimators the tolerance is the noise divided by the local slope.
* A tolerance is never widened to make a failing case pass: a failure is either a generator bug
  (fixed here, with a comment) or a defect reported in the findings.

``METRIC_ROWS`` / ``run_case`` are reused by the accuracy-table script.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Callable

import numpy as np
import pytest
from scipy import optimize

from aerolab.core import curves as C
from aerolab.core import materials as M
from aerolab.core import mechanics as MECH
from aerolab.core import fibre_analysis as F

LEVELS = (0.0, 0.005, 0.02)       # noise levels: 0 %, 0.5 %, 2 %
N_CASES = 40
Z = 4.5                           # tolerance multiplier on a standard error (two-sided p ~ 7e-6)
LN2 = math.log(2.0)


# ---------------------------------------------------------------------------
# infrastructure
# ---------------------------------------------------------------------------
@dataclass
class Check:
    metric: str                       # metric name in AnalysisResult (or a label when `getter` is given)
    truth: float
    tol: float                        # absolute tolerance
    getter: Callable | None = None    # optional: res -> value (instead of res.value(metric))
    note: str = ""
    defect: str = ""                  # known analyser defect/limitation (see the findings): a miss is an xfail, not a pass

    @property
    def weak(self) -> bool:
        """The tolerance is >= 100 % of the truth: the case barely constrains the parameter."""
        return math.isfinite(self.tol) and abs(self.truth) > 0 and self.tol >= abs(self.truth)


@dataclass
class Case:
    analyser: str
    fn: Callable
    args: tuple
    kwargs: dict = field(default_factory=dict)
    checks: list[Check] = field(default_factory=list)
    expect: str = "ok"                # ok | raises | either
    level: float = 0.0
    refusal_ok: bool = False          # a ValueError is an acceptable answer for this noisy case


def evaluate(case: Case) -> dict:
    """Run one case. Returns {'status': ok|refused|error, 'rows': [(metric, got, truth, err, tol, ok, weak)]}."""
    try:
        res = case.fn(*case.args, **case.kwargs)
    except ValueError as exc:
        return {"status": "refused", "msg": str(exc), "rows": []}
    rows = []
    for ck in case.checks:
        got = ck.getter(res) if ck.getter else res.value(ck.metric)
        if got is None:
            rows.append((ck.metric, float("nan"), ck.truth, float("inf"), ck.tol, False, ck.weak, ck.defect))
            continue
        got = float(got)
        if math.isinf(ck.truth):
            good = got == ck.truth
            err = 0.0 if good else float("inf")
        elif math.isnan(ck.truth):
            good = math.isnan(got)
            err = 0.0 if good else float("inf")
        elif not math.isfinite(got):
            good, err = False, float("inf")
        else:
            err = abs(got - ck.truth)
            good = err <= ck.tol
        rows.append((ck.metric, got, ck.truth, err, ck.tol, good, ck.weak, ck.defect))
    return {"status": "ok", "rows": rows}


def classify(case: Case, out: dict) -> tuple[str, str]:
    """('pass'|'known'|'fail', message). 'known' = every miss is a documented analyser defect."""
    if case.expect == "raises":
        return ("pass", "") if out["status"] == "refused" else ("fail", "expected a ValueError, but the analyser returned a result")
    if out["status"] == "refused":
        if case.expect == "either" or case.refusal_ok:
            return "pass", ""
        return "fail", f"unexpected ValueError: {out['msg']}"
    bad = [r for r in out["rows"] if not r[5]]
    if not bad:
        return "pass", ""
    msg = "; ".join(f"{r[0]}: got {r[1]:.10g}, truth {r[2]:.10g}, |err| {r[3]:.4g} > tol {r[4]:.4g}" for r in bad)
    if all(r[7] for r in bad):
        return "known", msg + " [KNOWN DEFECT: " + " | ".join(sorted({r[7] for r in bad})) + "]"
    return "fail", msg


def verdict(case: Case, out: dict) -> str | None:
    """None when the case passes or only misses on a documented defect."""
    kind, msg = classify(case, out)
    return None if kind in ("pass", "known") else msg


def rel_tol(truth: float, rel: float, floor: float = 0.0) -> float:
    return rel * abs(truth) + floor


def num_jac(f: Callable, p: np.ndarray, rel: float = 1e-6) -> np.ndarray:
    p = np.asarray(p, float)
    cols = []
    for i in range(p.size):
        h = rel * max(abs(p[i]), 1e-9)
        up, dn = p.copy(), p.copy()
        up[i] += h
        dn[i] -= h
        cols.append((np.asarray(f(up)) - np.asarray(f(dn))) / (2 * h))
    return np.column_stack(cols)


def param_se(jac: np.ndarray, sigma: float) -> np.ndarray:
    """1-sigma parameter errors of a least-squares fit with iid noise `sigma` on the rows of `jac`.
    Returns +inf where the design cannot identify the parameter (singular information matrix)."""
    info = jac.T @ jac
    if not np.all(np.isfinite(info)) or np.linalg.cond(info) > 1e13:
        return np.full(jac.shape[1], np.inf)
    return sigma * np.sqrt(np.diag(np.linalg.inv(info)))


def tol_from_se(se: float, level: float, truth: float, noise_free_rel: float) -> float:
    """4.5 SE for a noisy case; a numerical tolerance (relative) for a noise-free one."""
    if level == 0.0:
        return noise_free_rel * abs(truth)
    return Z * se + 1e-9 * abs(truth)


def ols_cov(x: np.ndarray, sig_y: np.ndarray) -> np.ndarray:
    """Covariance of the OLS line (intercept, slope) for heteroscedastic y noise `sig_y`."""
    X = np.column_stack([np.ones_like(x), x])
    H = np.linalg.solve(X.T @ X, X.T)
    return (H * sig_y ** 2) @ H.T


def logistic(x):
    return 0.5 * (1.0 + np.tanh(0.5 * x))


# ---------------------------------------------------------------------------
# 1. tensile stress-strain
# ---------------------------------------------------------------------------
def gen_stress_strain(rng, lvl):
    E = 10 ** rng.uniform(0.0, 5.0)                    # 1 MPa .. 100 GPa
    ey = 10 ** rng.uniform(0.0, 1.3)                   # % strain where the linear region ends (1..20 %)
    brittle = rng.random() < 0.25
    h = rng.uniform(0.01, 0.10)                        # post-yield hardening slope as a fraction of E
    eb = ey if brittle else ey * rng.uniform(2.0, 12.0)
    H = 0.0 if brittle else h * E
    n = int(rng.integers(300, 2001))
    e = np.linspace(0.0, eb, n)
    s = np.where(e <= ey, E * e / 100.0, E * ey / 100.0 + H * (e - ey) / 100.0)
    uts = float(s[-1])
    tail = np.linspace(eb * 1.002, eb * 1.01, int(rng.integers(3, 6)))
    e = np.concatenate([e, tail])
    s = np.concatenate([s, np.zeros(tail.size)])       # load cell reads ~0 after failure
    sig = lvl * uts
    sn = s + rng.normal(0.0, sig, s.size) if sig > 0 else s
    de = eb / (n - 1)
    # Offset yield (0.2 %): intersection of E(eps-0.002) with the hardening line.
    # The maximum of n noisy samples sits about sqrt(2 ln n) sigma above the truth (extreme-value theory); +1 sigma margin.
    checks = [Check("Ultimate tensile strength", uts, rel_tol(uts, 1e-9) + (math.sqrt(2.0 * math.log(n)) + 1.0) * sig,
                    note="max of noisy samples is biased up by ~sqrt(2 ln n) sigma"),
              Check("Elongation at break", eb, 1.5 * de + 1e-9,
                    note="last sample before the load drops: within one spacing")]
    # modulus: smallest allowed window (>= max(0.5 %, 2 % of eb) strain and >= 8 points) sets the noise
    span = max(0.5, 0.02 * eb, 7 * de)
    npts = max(8, span / de + 1)
    # slope SE of an OLS line of N equispaced points over span: sigma*sqrt(12)/(sqrt(N)*span/100)
    se_E = sig * math.sqrt(12.0) / (math.sqrt(npts) * span / 100.0)
    checks.append(Check("Young's modulus", E, tol_from_se(se_E, lvl, E, 1e-6), note="smallest admissible fit window",
                        defect=("E is biased high by ~0.4 SE under noise (steepest-window selection, curves.py:_auto_modulus); "
                                "1 % of noisy curves exceed 4.5 SE") if lvl >= 0.02 else ""))
    # toughness: trapezoid of the piecewise-linear truth; noise integrates out
    sy = E * ey / 100.0
    tough = (0.5 * sy * ey / 100.0 + 0.5 * (sy + uts) * (eb - ey) / 100.0) if not brittle else 0.5 * uts * eb / 100.0
    checks.append(Check("Toughness", tough, 0.002 * tough + Z * sig * (eb / 100.0) / math.sqrt(n) + 1e-9,
                        note="area; white noise averages out as 1/sqrt(N)"))
    # offset yield: identifiable only when the noise is below the offset gap E*0.002
    if not brittle and (lvl == 0.0 or Z * sig < 0.5 * E * 0.002):
        eps = (E * (ey / 100.0 + 0.002) - H * ey / 100.0) / (E - H) * 100.0
        ys = E * ey / 100.0 + H * (eps - ey) / 100.0
        checks.append(Check("Yield stress", ys, 0.01 * ys + 2 * H * de / 100.0 + Z * sig + 1e-9))
    return Case("stress_strain", C.analyze_stress_strain, (e, sn), {}, checks, level=lvl)


# ---------------------------------------------------------------------------
# 2. cyclic tension
# ---------------------------------------------------------------------------
def gen_cyclic(rng, lvl):
    emax = rng.uniform(20.0, 300.0)                    # % strain
    k = 10 ** rng.uniform(-1.0, 1.7)                   # MPa, initial slope per unit strain
    c = k * rng.uniform(0.0, 1.0)                      # stiffening term
    p = rng.uniform(1.2, 2.5)                          # unloading curve exponent
    ncyc = int(rng.integers(2, 7))
    ps1 = emax * rng.uniform(0.03, 0.30)
    slack = rng.random() < 0.5                         # crosshead returns to 0 (load goes slightly negative) or stops at the set
    npc = int(rng.integers(120, 400))                  # points per half cycle
    ps = [ps1 * (1 + 0.12 * j) for j in range(ncyc)]   # permanent set grows cycle by cycle
    ps = [min(v, 0.6 * emax) for v in ps]
    fsoft = [1.0 - 0.25 * (1.0 - math.exp(-j / 1.5)) for j in range(ncyc)]
    E_, S_ = [], []
    truth = []
    prev = 0.0
    for j in range(ncyc):
        U = (emax - prev) / 100.0
        peak = fsoft[j] * (k * U + c * U * U)
        eu = np.linspace(prev if j else 0.0, emax, npc)
        su = np.where(eu >= prev, fsoft[j] * (k * np.clip((eu - prev) / 100.0, 0, None)
                                              + c * np.clip((eu - prev) / 100.0, 0, None) ** 2), 0.0)
        e_end = 0.0 if slack else ps[j]
        ed = np.linspace(emax, e_end, npc)
        x = np.clip((ed - ps[j]) / (emax - ps[j]), 0.0, None)
        sd = peak * x ** p
        if slack:
            sd = np.where(ed < ps[j], -0.003 * peak * (ps[j] - ed) / ps[j], sd)
        E_ += [eu[:-1], ed[:-1] if j < ncyc - 1 else ed]
        S_ += [su[:-1], sd[:-1] if j < ncyc - 1 else sd]
        A_l = fsoft[j] * (k * U ** 2 / 2 + c * U ** 3 / 3)
        A_u = peak * (emax - ps[j]) / 100.0 / (p + 1)
        if slack:
            A_u -= 0.003 * peak * ps[j] / 100.0 / 2.0
        truth.append(dict(ps=ps[j], er=(emax - ps[j]) / emax * 100.0, hyst=A_l - A_u, peak=peak, A_l=A_l))
        prev = ps[j]
        if slack:
            prev = ps[j]
    e = np.concatenate(E_)
    s = np.concatenate(S_)
    # strain waveform for slack variant returns to 0 each cycle; for the other variant to ps[j]
    sig = lvl * truth[0]["peak"]
    sn = s + rng.normal(0.0, sig, s.size) if sig > 0 else s
    de = emax / npc

    def ps_tol(t, peak):
        # With noise the first strictly-negative reading occurs where the tangentially vanishing
        # unloading curve sinks into the noise: peak*x^p = 4 sigma  ->  x = (4 sigma/peak)^(1/p).
        amb = (Z * 0.9 * lvl * truth[0]["peak"] / peak) ** (1.0 / p) * (emax - t["ps"]) if lvl > 0 else 0.0
        return 2.0 * de + amb

    f, l = truth[0], truth[-1]
    checks = [Check("Cycles detected", float(ncyc), 0.0),
              Check("Permanent set, cycle 1", f["ps"], ps_tol(f, f["peak"])),
              Check("Permanent set, last cycle", l["ps"], ps_tol(l, l["peak"])),
              Check("ER/εmax, cycle 1", f["er"], 100.0 * ps_tol(f, f["peak"]) / emax),
              Check("ER/εmax, last cycle", l["er"], 100.0 * ps_tol(l, l["peak"]) / emax),
              Check("Peak stress, cycle 1", f["peak"], rel_tol(f["peak"], 2e-3) + 3.5 * sig),
              Check("Peak stress, last cycle", l["peak"], rel_tol(l["peak"], 2e-3) + 3.5 * sig),
              # energies: trapezoid error on a smooth curve + noise averaging; compared to the loading work
              Check("Hysteresis energy, cycle 1", f["hyst"], 0.02 * f["A_l"] + Z * sig * emax / 100.0 / math.sqrt(npc)),
              Check("Hysteresis energy, last cycle", l["hyst"], 0.02 * l["A_l"] + Z * sig * emax / 100.0 / math.sqrt(npc))]
    return Case("cyclic_tension", C.analyze_cyclic_tension, (e, sn), {}, checks, level=lvl)


# ---------------------------------------------------------------------------
# 3. S-N (Basquin) and strain-life
# ---------------------------------------------------------------------------
def _life_scatter(lvl):
    """Scatter of log10(life) at a given stress. Fatigue lives scatter by tenths of a decade, far more than
    a load cell's 0.5-2 %, so the nominal noise level is mapped to sd(log10 N) = 10 x level
    (0, 0.05, 0.20 dex). The scatter is on LIFE, the dependent variable of the ASTM E739 regression
    the analyser uses; noise on stress would bias any regression through errors-in-variables."""
    return 10.0 * lvl


def gen_basquin(rng, lvl):
    b = rng.uniform(-0.20, -0.05)
    sf = 10 ** rng.uniform(math.log10(300), math.log10(3000))
    n = int(rng.integers(8, 31))
    u = rng.uniform(3.0, 7.0, n)                        # log10(2N) design
    u[0], u[1] = 3.0, 7.0                               # guarantee a 4-decade span
    sa = sf * 10 ** (b * u)
    sd = _life_scatter(lvl)
    un = u + rng.normal(0.0, sd, n) if sd > 0 else u
    cycles = 10 ** un / 2.0
    ls = np.log10(sa)
    sxx = float(np.sum((ls - ls.mean()) ** 2))
    m = 1.0 / b
    se_m = sd / math.sqrt(sxx)
    se_b = se_m / m ** 2
    suu = float(np.sum((u - u.mean()) ** 2))
    se_logsf = abs(b) * sd * math.sqrt(1.0 / n + u.mean() ** 2 / suu)    # inverse-regression delta method
    sf_tol = sf * (10 ** (Z * se_logsf) - 1.0) if lvl else 1e-6 * sf
    checks = [Check("Fatigue strength exponent b", b, tol_from_se(se_b, lvl, b, 1e-6)),
              Check("Fatigue strength coefficient σ'f", sf, sf_tol)]
    return Case("sn_basquin", C.fit_sn_basquin, (cycles, sa), {}, checks, level=lvl)


def gen_strain_life(rng, lvl):
    b = rng.uniform(-0.15, -0.05)
    c = rng.uniform(-0.80, -0.40)
    sfe = 10 ** rng.uniform(math.log10(0.002), math.log10(0.02))    # sigma'f / E
    ef = 10 ** rng.uniform(math.log10(0.05), math.log10(1.0))
    n = int(rng.integers(8, 26))
    u = rng.uniform(2.0, 6.0, n)
    u[0], u[1] = 2.0, 6.0
    ea = sfe * 10 ** (b * u)
    pa = ef * 10 ** (c * u)
    sd = _life_scatter(lvl)
    un = u + rng.normal(0.0, sd, n) if sd > 0 else u
    cycles = 10 ** un / 2.0
    suu = float(np.sum((u - u.mean()) ** 2))

    def se_exp(ex, amp):
        la = np.log10(amp)
        sxx = float(np.sum((la - la.mean()) ** 2))
        return (sd / math.sqrt(sxx)) / (1.0 / ex) ** 2

    def se_log_coef(ex):
        return abs(ex) * sd * math.sqrt(1.0 / n + u.mean() ** 2 / suu)

    checks = [Check("Fatigue strength exponent b", b, tol_from_se(se_exp(b, ea), lvl, b, 1e-6)),
              Check("Fatigue ductility exponent c", c, tol_from_se(se_exp(c, pa), lvl, c, 1e-6)),
              Check("σ'f / E", sfe, sfe * (10 ** (Z * se_log_coef(b)) - 1.0) if lvl else 1e-6 * sfe),
              Check("Fatigue ductility coefficient ε'f", ef, ef * (10 ** (Z * se_log_coef(c)) - 1.0) if lvl else 1e-6 * ef)]
    if lvl == 0.0:
        two_nt = (ef / sfe) ** (1.0 / (b - c))
        checks.append(Check("Transition life 2Nt", two_nt, 1e-6 * two_nt))
    return Case("strain_life", C.fit_strain_life, (cycles, ea, pa), {"bootstrap": 0}, checks, level=lvl)


# ---------------------------------------------------------------------------
# 4. TGA
# ---------------------------------------------------------------------------
def gen_tga(rng, lvl):
    L = rng.uniform(20.0, 95.0)                          # % mass lost in the step
    s = rng.uniform(6.0, 40.0)                           # logistic width (deg C); DTG FWHM = 3.52 s
    Tc = rng.uniform(180.0, 700.0)
    Tc = max(Tc, 25.0 + 14.0 * s)
    Tend = min(1000.0, Tc + 14.0 * s + 40.0)
    n = int(rng.integers(300, 2001))
    T = np.linspace(25.0, Tend, n)
    w = 100.0 - L * logistic((T - Tc) / s)
    sig = lvl * L
    wn = w + rng.normal(0.0, sig, n) if sig > 0 else w
    dT = (Tend - 25.0) / (n - 1)
    checks = []
    for thr in (5.0, 10.0, 50.0, 65.0):
        f = thr / L
        name = f"T at {thr:g} % loss"
        if 0.12 <= f <= 0.88:
            Tt = Tc + s * math.log(f / (1.0 - f))
            slope = L / s * f * (1.0 - f)                # %/deg C at the crossing
            checks.append(Check(name, Tt, 2.0 * dT + (Z * sig / slope if lvl else 1e-9),
                                note="noise / local slope; first-crossing bias is below 4.5 sigma"))
        elif thr > L + Z * sig + 1e-6 and f > 1.0:
            checks.append(Check(name, float("nan"), 0.0, note="threshold above the total loss: must be NaN"))
    resid = 100.0 - L * logistic((Tend - Tc) / s)
    checks.append(Check("Residue at final temperature", resid, 1e-9 + Z * sig))
    # loss is relative to the FIRST sample (which sits a hair below 100 because the logistic has a tail there)
    checks.append(Check("Total mass loss", (w[0] - w[-1]) / w[0] * 100.0, 1e-9 + Z * sig * math.sqrt(2.0)))
    # The DTG maximum is a flat top: it falls by only 1 % at +-0.2 s from the peak (sech^2: 1 - x^2/4s^2), so even
    # a noise-free numerical derivative (savgol + gradient, ~1e-3 relative accuracy) cannot place it better than
    # that. Noise widens the ambiguity roughly in proportion to the noise level.
    noisy_tga = ("with weight noise of ~1-2 wt % (sd = 2 % of the step) the DTG peak list and the step count include "
                 "noise spikes (fixed 8 % / 5 % prominence floors, curves.py analyze_tga + materials.tga_steps)") if lvl >= 0.02 else ""
    checks.append(Check("DTG peak 1", Tc, dT + s * (0.2 + 40.0 * lvl),
                        note="peak position; flat top of the DTG peak", defect=noisy_tga))
    checks.append(Check("Onset temperature", Tc - 2.0 * s, 2 * dT + s * (0.15 + 40.0 * lvl),
                        note="logistic: tangent at the inflection meets the baseline at Tc - 2s"))
    checks.append(Check("Decomposition steps", 1.0, 0.0, defect=noisy_tga))
    return Case("tga", C.analyze_tga, (T, wn), {}, checks, level=lvl)


# ---------------------------------------------------------------------------
# 5. DSC
# ---------------------------------------------------------------------------
def gen_dsc(rng, lvl):
    Tm = rng.uniform(80.0, 250.0)
    dH = 10 ** rng.uniform(math.log10(5.0), math.log10(300.0))      # J/g
    sp = rng.uniform(1.5, 8.0)                                      # peak sigma, deg C
    rate = rng.uniform(5.0, 40.0)                                   # deg C/min
    half = rng.uniform(60.0, 150.0)                                  # a real scan is 120-300 deg C wide
    dt = rng.uniform(0.1, 0.5)
    T = np.arange(Tm - half, Tm + half, dt)
    rs = rate / 60.0
    h = dH * rs / (sp * math.sqrt(2.0 * math.pi))                   # peak height, W/g
    q = -h * np.exp(-0.5 * ((T - Tm) / sp) ** 2)
    sig = lvl * h
    qn = q + rng.normal(0.0, sig, T.size) if sig > 0 else q
    win = 14.0 * sp
    nwin = win / dt
    sd_dh = (sig * dt * math.sqrt(nwin) + 0.7 * win * sig) / rs     # integral noise + chord-end noise
    # The analyser smooths with a Savitzky-Golay window of 5 % of the POINTS, whatever the peak width; once the window is
    # more than ~2.5 peak sigmas wide, the cubic filter rings and the integration limits move into the side lobes.
    win_c = max(5, int(T.size * 0.05) | 1) * dt
    ringing = (f"smoothing window {win_c:.1f} deg C = {win_c / sp:.1f} peak sigmas: Savitzky-Golay ringing inflates "
               "the integrated enthalpy (curves.py:_smooth / analyze_dsc)") if win_c / sp > 2.5 else ""
    checks = [Check("Endothermic peak (Tm)", Tm, 1.5 * dt + sp * math.sqrt(5.0 * lvl / math.sqrt(5.0))),
              Check("Melting enthalpy ΔHm", dH, 0.01 * dH + Z * sd_dh,
                    note="1 % for the tails beyond the integration limits", defect=ringing)]
    return Case("dsc", C.analyze_dsc, (T, qn), {"heating_rate": rate}, checks, level=lvl)


def gen_dsc_tg(rng, lvl):
    Tg = rng.uniform(40.0, 160.0)
    w = rng.uniform(1.0, 4.0)
    rate = 20.0
    dcp = rng.uniform(0.05, 0.6)                                    # step in heat flow, W/g
    T = np.arange(Tg - 60.0, Tg + 60.0, rng.uniform(0.1, 0.4))
    q = -0.05 - dcp * logistic((T - Tg) / w)
    sig = lvl * dcp
    qn = q + rng.normal(0.0, sig, T.size) if sig > 0 else q
    checks = [Check("Glass transition estimate", Tg, 0.5 * w + 1.0 + (15.0 * lvl * 10.0 * w if lvl else 0.0),
                    note="steepest point of the sigmoid is its midpoint")]
    return Case("dsc_tg", C.analyze_dsc, (T, qn), {"heating_rate": rate}, checks, level=lvl)


# ---------------------------------------------------------------------------
# 6. BET
# ---------------------------------------------------------------------------
def gen_bet(rng, lvl):
    Cc = 10 ** rng.uniform(math.log10(5.0), math.log10(500.0))
    vm = 10 ** rng.uniform(math.log10(5.0), math.log10(500.0))      # cm3/g STP
    n_in = int(rng.integers(6, 41))
    x = np.concatenate([np.sort(rng.uniform(0.01, 0.045, 3)),
                        np.sort(rng.uniform(0.05, 0.30, n_in)),
                        np.sort(rng.uniform(0.35, 0.95, 4)), [0.99]])
    v = vm * Cc * x / ((1 - x) * (1 + (Cc - 1) * x))
    vn = v * (1.0 + rng.normal(0.0, lvl, v.size)) if lvl else v
    m = (x >= 0.05) & (x <= 0.30)
    xf = x[m]
    yv = xf / (v[m] * (1 - xf))
    cov = ols_cov(xf, lvl * yv)                       # relative noise in V -> same relative noise in y
    a0 = 1.0 / (vm * Cc)
    s1 = (Cc - 1.0) / (vm * Cc)
    # Vm = 1/(a+b); C = 1 + b/a (delta method on the OLS covariance)
    g_vm = -vm ** 2 * np.array([1.0, 1.0])
    se_vm = math.sqrt(g_vm @ cov @ g_vm)
    g_c = np.array([-s1 / a0 ** 2, 1.0 / a0])
    se_c = math.sqrt(g_c @ cov @ g_c)
    surf = vm * C.AVOGADRO * C.N2_CROSS_SECTION / C.MOLAR_VOLUME_STP
    pv = float(v[-1]) * C.N2_LIQUID_FACTOR
    se_a = math.sqrt(cov[0, 0])
    checks = [Check("Monolayer volume Vm", vm, tol_from_se(se_vm, lvl, vm, 1e-6)),
              Check("BET surface area", surf, tol_from_se(se_vm * surf / vm, lvl, surf, 1e-6)),
              # 1/(Vm C) is the BET-plot intercept: a linear, Gaussian parameter. C itself is a ratio of two noisy
              # fit parameters (heavy-tailed when the intercept is near zero), so it is checked directly only in the
              # regime where the delta method is valid (relative SE < 25 %).
              Check("BET intercept 1/(Vm·C)", a0, tol_from_se(se_a, lvl, a0, 1e-6),
                    getter=lambda r: 1.0 / (r.value("Monolayer volume Vm") * r.value("BET C constant"))),
              Check("Total pore volume", pv, Z * lvl * pv + 1e-6 * pv)]
    if lvl == 0.0 or se_c < 0.25 * Cc:
        checks.insert(2, Check("BET C constant", Cc, tol_from_se(se_c, lvl, Cc, 1e-6)))
    # With noise, a negative fitted intercept (more likely at large C) makes the analyser refuse -
    # an acceptable, loud answer; refusals are counted in the table.
    return Case("bet", C.analyze_sorption_bet, (x, vn), {}, checks, level=lvl, refusal_ok=lvl > 0)


# ---------------------------------------------------------------------------
# 7. rheology: Herschel-Bulkley and G'=G'' crossover
# ---------------------------------------------------------------------------
def gen_hb(rng, lvl):
    ty = 0.0 if rng.random() < 0.15 else 10 ** rng.uniform(-0.5, 1.7)    # 0.3 .. 50 Pa (or none)
    K = 10 ** rng.uniform(-1.0, 1.3)
    n = rng.uniform(0.3, 1.2)
    npt = int(rng.integers(15, 61))
    g = np.logspace(-1.0, 3.0, npt)
    tau = ty + K * g ** n
    taun = tau * (1.0 + rng.normal(0.0, lvl, npt)) if lvl else tau
    # relative weighting: weighted residual sd = level; Jacobian wrt (tau_y, K, n)
    J = np.column_stack([np.ones_like(g), g ** n, K * g ** n * np.log(g)]) / tau[:, None]
    se = param_se(J, lvl) if lvl else np.zeros(3)
    names = [("Yield stress τy", ty), ("Consistency index K", K), ("Flow index n", n)]
    checks = []
    for (nm, tv), s_ in zip(names, se):
        # The yield stress is bounded at >= 0, so a true value of 0 can only be missed one-sidedly
        # a true zero (yield stress bound at >= 0) has no relative scale: use 1e-3 of the smallest stress
        checks.append(Check(nm, tv, tol_from_se(s_, lvl, tv, 1e-4) + (1e-3 * float(tau.min()) if tv == 0 else 0.0)))
    return Case("herschel_bulkley", C.fit_herschel_bulkley, (g, taun), {}, checks, level=lvl)


def gen_crossover(rng, lvl):
    a = rng.uniform(1.0, 3.0)                           # G' roll-off sharpness
    xa = 10 ** rng.uniform(-0.5, 1.5)
    G0 = 10 ** rng.uniform(1.0, 5.0)
    kk = rng.uniform(0.2, 0.9)                          # G'' rises as a weak power law
    r0 = rng.uniform(0.05, 0.4)                         # tan(delta) at low stress
    Gp = lambda x: G0 / (1.0 + (x / xa) ** a)
    Gpp = lambda x: G0 * r0 * (1.0 + (x / xa) ** kk)
    f = lambda lx: math.log10(Gp(10 ** lx)) - math.log10(Gpp(10 ** lx))
    lx_all = np.linspace(-2.0, 4.0, 4001)
    fv = np.array([f(v) for v in lx_all])
    sgn = np.flatnonzero(np.diff(np.sign(fv)) != 0)
    if sgn.size == 0:                                   # extremely rare: pick a shape that crosses
        r0 = 0.1
        Gpp = lambda x: G0 * r0 * (1.0 + (x / xa) ** kk)
        fv = np.array([f(v) for v in lx_all])
        sgn = np.flatnonzero(np.diff(np.sign(fv)) != 0)
    lxc = optimize.brentq(f, lx_all[sgn[0]], lx_all[sgn[0] + 1], xtol=1e-12)
    xc = 10 ** lxc
    gc = Gp(xc)
    npt = int(rng.integers(20, 81))
    x = np.logspace(-2.0, 4.0, npt)
    gp = Gp(x) * np.exp(rng.normal(0.0, lvl, npt)) if lvl else Gp(x)
    gpp = Gpp(x) * np.exp(rng.normal(0.0, lvl, npt)) if lvl else Gpp(x)
    h = 6.0 / (npt - 1)                                  # grid spacing in decades
    eps = 1e-4
    slope = (f(lxc + eps) - f(lxc - eps)) / (2 * eps)    # d(log G' - log G'')/d log x
    curv = abs(f(lxc + 1e-2) - 2 * f(lxc) + f(lxc - 1e-2)) / 1e-4
    interp_dec = h * h / 8.0 * curv / abs(slope)         # linear-interpolation error in the log-log crossing
    noise_dec = Z * math.sqrt(2.0) * lvl / abs(slope)    # ln-noise of both moduli -> decades
    dx_dec = interp_dec + noise_dec
    tol_x = xc * (10 ** dx_dec - 1.0) * 1.05
    # modulus at the crossing: slope of log G' vs log x times the x error, plus its own noise
    sl_gp = abs((math.log10(Gp(10 ** (lxc + eps))) - math.log10(Gp(10 ** (lxc - eps)))) / (2 * eps))
    tol_g = gc * (10 ** (sl_gp * dx_dec + Z * lvl) - 1.0) * 1.05
    checks = [Check("Flow point (G′ = G″)", xc, tol_x), Check("Modulus at crossover", gc, tol_g)]
    return Case("crossover", C.find_moduli_crossover, (x, gp, gpp), {}, checks, level=lvl)


# ---------------------------------------------------------------------------
# 8. thermal point, power-law scaling, k(rho)
# ---------------------------------------------------------------------------
def gen_thermal_point(rng, lvl):
    k = 10 ** rng.uniform(0.0, 3.0)                        # 1 .. 1000 mW/(m K)
    rho = 10 ** rng.uniform(-2.0, 1.0)                     # 0.01 .. 10 g/cm3
    cp = 10 ** rng.uniform(2.0, 4.0)                       # 100 .. 10000 J/(kg K)
    t = 10 ** rng.uniform(-1.0, 2.0)                       # 0.1 .. 100 mm
    ksi, rsi = k * 1e-3, rho * 1000.0
    R = t * 1e-3 / ksi
    checks = [Check("Thermal diffusivity", ksi / (rsi * cp) * 1e6, 1e-9 * ksi / (rsi * cp) * 1e6),
              Check("Thermal effusivity", math.sqrt(ksi * rsi * cp), 1e-9 * math.sqrt(ksi * rsi * cp)),
              Check("Volumetric heat capacity", rsi * cp / 1e6, 1e-9 * rsi * cp / 1e6),
              Check("R-value", R, 1e-9 * R), Check("Clo value", R / 0.155, 1e-9 * R / 0.155)]
    return Case("thermal_point", C.analyze_thermal_point, (k, rho, cp, t), {}, checks, level=lvl)


def gen_power_law(rng, lvl):
    nexp = rng.uniform(0.5, 4.0)
    A = 10 ** rng.uniform(-1.0, 3.0)
    span = 10 ** rng.uniform(math.log10(1.3), math.log10(20.0))
    rho0 = 10 ** rng.uniform(-2.0, 0.0)
    npt = int(rng.integers(5, 41))
    rho = rho0 * 10 ** rng.uniform(0.0, math.log10(span), npt)
    rho[0], rho[1] = rho0, rho0 * span
    rs = rng.choice([None, 1.0, 1.4])
    E = A * (rho / (rs if rs else 1.0)) ** nexp
    En = E * np.exp(rng.normal(0.0, lvl, npt)) if lvl else E
    x = np.log(rho / rs) if rs else np.log(rho)
    cov = ols_cov(x, np.full(npt, lvl))
    se_n, se_lnA = math.sqrt(cov[1, 1]), math.sqrt(cov[0, 0])
    checks = [Check("Scaling exponent n", nexp, tol_from_se(se_n, lvl, nexp, 1e-6)),
              Check("Prefactor", A, A * (math.exp(Z * se_lnA) - 1.0) if lvl else 1e-6 * A)]
    return Case("power_law", C.fit_power_law_scaling, (rho, En), {"rho_solid": rs}, checks, level=lvl)


def gen_k_density(rng, lvl):
    """Power-law k(rho) and, in a second form, a linear k(rho): exponent / slope recovered."""
    npt = int(rng.integers(6, 31))
    rho = np.sort(rng.uniform(0.02, 0.6, npt))
    rho[0], rho[-1] = 0.02, 0.6
    if rng.random() < 0.5:
        A, p = 10 ** rng.uniform(1.0, 2.5), rng.uniform(0.3, 1.5)
        k = A * rho ** p
        kn = k * np.exp(rng.normal(0.0, lvl, npt)) if lvl else k
        cov = ols_cov(np.log(rho), np.full(npt, lvl))
        checks = [Check("Power-law exponent", p, tol_from_se(math.sqrt(cov[1, 1]), lvl, p, 1e-6))]
    else:
        k0, sl = rng.uniform(5.0, 30.0), rng.uniform(20.0, 200.0)
        k = k0 + sl * rho
        sig = lvl * float(k.mean())
        kn = k + rng.normal(0.0, sig, npt) if lvl else k
        cov = ols_cov(rho, np.full(npt, sig))
        checks = [Check("k slope (linear)", sl, tol_from_se(math.sqrt(cov[1, 1]), lvl, sl, 1e-6))]
    return Case("k_density", M.fit_k_vs_density, (rho, kn), {}, checks, level=lvl)


# ---------------------------------------------------------------------------
# 9. relaxation and creep
# ---------------------------------------------------------------------------
def _fidelity(truth_fn, t_lo, t_hi, sigma, ptp):
    """Check on the whole fitted curve: RMS distance to the true curve over the calibration window."""
    grid = np.linspace(t_lo, t_hi, 300)
    tr = truth_fn(grid)

    def getter(res):
        gx, gy = res.curves["fit"]
        return float(np.sqrt(np.mean((np.interp(grid, gx, gy) - tr) ** 2)))
    # a fit through N noisy points tracks the truth to well under one sigma; 1 sigma is a safe ceiling
    return Check("fit curve RMS error", 0.0, 1.0 * sigma + 1e-3 * ptp, getter=getter)


def gen_relaxation(rng, lvl):
    kind = rng.choice(["Maxwell", "Standard linear solid", "Power law (Nutting)", "Prony (2 terms)"])
    scale = 10 ** rng.uniform(-1.0, 4.0)                    # MPa
    npt = int(rng.integers(60, 401))
    log_t = rng.random() < 0.5
    if kind == "Maxwell":
        tau = 10 ** rng.uniform(math.log10(2.0), math.log10(500.0))
        p = np.array([scale, tau])
        f = lambda t, p: p[0] * np.exp(-t / p[1])
        names = ["E0", "tau"]
        tmax = tau * rng.uniform(4.0, 10.0)
    elif kind == "Standard linear solid":
        tau = 10 ** rng.uniform(math.log10(2.0), math.log10(500.0))
        p = np.array([scale * rng.uniform(0.1, 0.6), scale, tau])
        f = lambda t, p: p[0] + p[1] * np.exp(-t / p[2])
        names = ["E_inf", "E1", "tau"]
        tmax = tau * rng.uniform(4.0, 10.0)
    elif kind == "Power law (Nutting)":
        p = np.array([scale, rng.uniform(0.03, 0.5)])
        f = lambda t, p: p[0] * np.power(np.clip(t, 1e-12, None), -p[1])
        names = ["E1", "n"]
        tmax = 10 ** rng.uniform(2.0, 4.0)
    else:
        t1 = 10 ** rng.uniform(math.log10(2.0), math.log10(50.0))
        t2 = t1 * rng.uniform(8.0, 30.0)
        p = np.array([scale * rng.uniform(0.1, 0.5), scale, t1, scale * rng.uniform(0.5, 1.5), t2])
        f = lambda t, p: p[0] + p[1] * np.exp(-t / p[2]) + p[3] * np.exp(-t / p[4])
        names = ["E_inf", "E1", "tau1", "E2", "tau2"]
        tmax = t2 * rng.uniform(4.0, 8.0)
    if kind == "Power law (Nutting)":
        t = np.geomspace(tmax / 1e3, tmax, npt)
    elif log_t:
        t = np.concatenate([[0.0], np.geomspace(tmax / 1e3, tmax, npt - 1)])
    else:
        t = np.linspace(0.0, tmax, npt)
    y = f(t, p)
    sig = lvl * float(y.max())
    yn = y + rng.normal(0.0, sig, npt) if sig > 0 else y
    use_step = rng.random() < 0.5
    step = 10 ** rng.uniform(-0.5, 1.5) if use_step else None  # 0.3 .. 30 % strain
    s_in = yn * (step / 100.0) if use_step else yn            # stress in MPa for a modulus E(t)
    # Jacobian wrt the parameters at the truth; additive noise sigma on E(t)
    J = num_jac(lambda q: f(t, q), p)
    se = param_se(J, sig) if sig else np.zeros(p.size)
    checks = []
    for nm, tv, s_ in zip(names, p, se):
        checks.append(Check(f"{kind}: {nm}", float(tv), tol_from_se(s_, lvl, float(tv), 1e-3)
                            + (1e-9 if tv == 0 else 0.0)))
    return Case("relaxation", MECH.analyze_relaxation, (t, s_in),
                {"strain_pct": step, "model": kind}, checks, level=lvl)


def gen_relaxation_auto(rng, lvl):
    """Model selection left on 'auto': the chosen model must reproduce the TRUE curve (parameters of an
    over-flexible runner-up are not unique, the curve is)."""
    tau = 10 ** rng.uniform(math.log10(2.0), math.log10(300.0))
    E0 = 10 ** rng.uniform(-1.0, 4.0)
    einf = E0 * rng.uniform(0.0, 0.5)
    tmax = tau * rng.uniform(5.0, 10.0)
    npt = int(rng.integers(60, 301))
    t = np.linspace(0.0, tmax, npt)
    fn = lambda tt: einf + (E0 - einf) * np.exp(-tt / tau)
    y = fn(t)
    sig = lvl * float(y.max())
    yn = y + rng.normal(0.0, sig, npt) if sig else y
    return Case("relaxation_auto", MECH.analyze_relaxation, (t, yn), {},
                [_fidelity(fn, 0.0, tmax, sig, float(np.ptp(y)))], level=lvl)


def gen_creep(rng, lvl):
    kind = rng.choice(["Kelvin–Voigt", "Standard linear solid", "Burgers", "Findley power law"])
    jscale = 10 ** rng.uniform(-4.0, 0.0)                    # 1/MPa
    npt = int(rng.integers(60, 401))
    if kind == "Kelvin–Voigt":
        tau = 10 ** rng.uniform(math.log10(2.0), math.log10(500.0))
        p = np.array([jscale, tau])
        f = lambda t, p: p[0] * (1 - np.exp(-t / p[1]))
        names, tmax = ["J_inf", "tau"], tau * rng.uniform(4.0, 10.0)
    elif kind == "Standard linear solid":
        tau = 10 ** rng.uniform(math.log10(2.0), math.log10(500.0))
        p = np.array([jscale * rng.uniform(0.2, 1.0), jscale, tau])
        f = lambda t, p: p[0] + p[1] * (1 - np.exp(-t / p[2]))
        names, tmax = ["J0", "J1", "tau"], tau * rng.uniform(4.0, 10.0)
    elif kind == "Burgers":
        tau = 10 ** rng.uniform(math.log10(2.0), math.log10(200.0))
        tmax = tau * rng.uniform(6.0, 12.0)
        p = np.array([jscale * rng.uniform(0.2, 1.0), jscale, tau, jscale * rng.uniform(0.3, 1.0) / tmax])
        f = lambda t, p: p[0] + p[1] * (1 - np.exp(-t / p[2])) + p[3] * t
        names = ["J0", "J1", "tau", "1/eta"]
    else:
        tmax = 10 ** rng.uniform(2.0, 4.0)
        p = np.array([jscale * rng.uniform(0.2, 1.0), jscale / tmax ** 0.3, rng.uniform(0.1, 0.6)])
        f = lambda t, p: p[0] + p[1] * np.power(np.clip(t, 0, None), p[2])
        names = ["J0", "A", "n"]
    t = np.linspace(0.0, tmax, npt)
    y = f(t, p)
    sig = lvl * float(y.max())
    yn = y + rng.normal(0.0, sig, npt) if sig > 0 else y
    s_app = 10 ** rng.uniform(-0.5, 1.5)                    # applied stress, MPa
    strain_pct = yn * s_app * 100.0                         # strain from compliance J = eps / sigma
    J = num_jac(lambda q: f(t, q), p)
    se = param_se(J, sig) if sig else np.zeros(p.size)
    checks = []
    # Compliance of 1e-4 1/MPa used to stop curve_fit early (R2 = 0.96 on exact data) until mechanics.py scaled the fit;
    # these cases are now the regression test for that fix.
    for nm, tv, s_ in zip(names, p, se):
        checks.append(Check(f"{kind}: {nm}", float(tv), tol_from_se(s_, lvl, float(tv), 1e-3)))
    return Case("creep", MECH.analyze_creep, (t, strain_pct),
                {"stress_mpa": s_app, "model": kind}, checks, level=lvl)


# ---------------------------------------------------------------------------
# 10. fibre-spinning analysers
# ---------------------------------------------------------------------------
def gen_viscosity_cross(rng, lvl):
    eta0 = 10 ** rng.uniform(0.0, 5.0)
    eta_inf = eta0 * 10 ** rng.uniform(-3.0, -1.0)
    m = rng.uniform(0.3, 1.0)
    npt = int(rng.integers(15, 61))
    g = np.logspace(-2.0, 3.0, npt)
    lam = 10 ** (-rng.uniform(-1.0, 2.0))               # 1/lambda in 0.1..100 1/s: both plateaus inside the 0.01..1000 sweep
    p = np.array([eta0, eta_inf, lam, m])
    f = lambda q: np.log10(q[1] + (q[0] - q[1]) / (1.0 + (q[2] * g) ** q[3]))
    eta = 10 ** f(p)
    sd10 = lvl / math.log(10.0)
    etan = eta * np.exp(rng.normal(0.0, lvl, npt)) if lvl else eta
    se = param_se(num_jac(f, p), sd10) if lvl else np.zeros(4)
    names = ["Zero-shear viscosity η0", "Infinite-shear viscosity η∞", "Time constant λ", "Shear-thinning index"]
    checks = [Check(nm, float(tv), tol_from_se(s_, lvl, float(tv), 1e-3)) for nm, tv, s_ in zip(names, p, se)]
    return Case("viscosity_cross", F.fit_viscosity_curve, (g, etan), {"model": "Cross"}, checks, level=lvl)


def gen_viscosity_powerlaw(rng, lvl):
    K = 10 ** rng.uniform(-1.0, 4.0)
    n = rng.uniform(0.2, 1.0)
    npt = int(rng.integers(8, 61))
    g = np.logspace(rng.uniform(-2.0, 0.0), rng.uniform(1.0, 3.0), npt)
    eta = K * g ** (n - 1.0)
    etan = eta * np.exp(rng.normal(0.0, lvl, npt)) if lvl else eta
    cov = ols_cov(np.log(g), np.full(npt, lvl))
    checks = [Check("Shear-thinning index", n, tol_from_se(math.sqrt(cov[1, 1]), lvl, n, 1e-6))]
    return Case("viscosity_power", F.fit_viscosity_curve, (g, etan), {"model": "Power law"}, checks, level=lvl)


def gen_transient(rng, lvl):
    tau = 10 ** rng.uniform(math.log10(2.0), math.log10(100.0))
    T0 = rng.uniform(15.0, 30.0)
    dT = rng.choice([-1.0, 1.0]) * rng.uniform(5.0, 60.0)
    Tinf = T0 + dT
    span = tau * rng.uniform(6.0, 12.0)
    dt = min(rng.uniform(0.04, 1.0), span / 100.0)
    t = np.arange(0.0, span, dt)
    t0 = float(t[0])
    y = Tinf + (T0 - Tinf) * np.exp(-(t - t0) / tau)
    sig = lvl * abs(dT)
    yn = y + rng.normal(0.0, sig, t.size) if sig > 0 else y
    p = np.array([T0, Tinf, tau])
    se = param_se(num_jac(lambda q: q[1] + (q[0] - q[1]) * np.exp(-(t - t0) / q[2]), p), sig) if sig else np.zeros(3)
    # settling times as the analyser defines them: fraction of (start -> mean of the last 5 % of the record)
    last = t >= t[-1] - 0.05 * (t[-1] - t[0])
    t_ss = float(np.mean(y[last]))
    checks = [Check("Time constant τ (exponential fit)", tau, tol_from_se(se[2], lvl, tau, 1e-4)),
              Check("Steady-state temperature", t_ss, Z * sig / math.sqrt(last.sum()) + 1e-9),
              Check("Initial temperature", T0, Z * 0.92 * sig + 2.0 * abs(dT) * (dt / tau) ** 2 + 1e-9,
                    note="line through the first three samples: intercept sd = 0.91 sigma")]
    full = t_ss - T0
    for frac in (0.63, 0.90, 0.95, 0.99):
        lev = frac * full
        # time at which the true curve reaches `frac` of the change from start to the estimated steady state
        ratio = 1.0 - lev / (Tinf - T0)
        if 0.0 < ratio < 1.0:
            tt = -tau * math.log(ratio)
            slope = abs(dT) / tau * ratio                       # deg C / s at that moment
            checks.append(Check(f"t{int(round(frac * 100))}", tt, 2.0 * dt + (Z * sig / slope if lvl else 1e-9),
                                note="noise / local slope"))
    return Case("temperature_transient", F.analyze_temperature_transient, (t, yn), {}, checks, level=lvl)


def _d180(a, b):
    """Angular distance modulo 180 deg."""
    return abs((a - b + 90.0) % 180.0 - 90.0)


def _wrapped_profile(a, c, w, two):
    d1 = np.mod(a - c + 180.0, 360.0) - 180.0
    s = np.exp(-4.0 * LN2 * d1 ** 2 / w ** 2)
    if two:
        d2 = np.mod(a - c, 360.0) - 180.0
        s = s + np.exp(-4.0 * LN2 * d2 ** 2 / w ** 2)
    return s


def _truth_fwhm(c, w, two, smooth=5.0):
    """FWHM of the clean profile by the analyser's definition (baseline = minimum, half of the rest),
    after the same +-smooth/2 boxcar average, computed on a dense independent grid."""
    a = np.arange(0.0, 360.0, 0.05)
    s = _wrapped_profile(a, c, w, two)
    if smooth > 0:
        k = int(round(smooth / 0.05))
        kern = np.ones(k) / k
        s = np.convolve(np.concatenate([s[-k:], s, s[:k]]), kern, mode="same")[k:-k]
    v = s - s.min()
    ip = int(np.argmax(v))
    half = v[ip] / 2.0
    n = a.size
    r = ip
    while v[r % n] > half and r - ip < n:
        r += 1
    l = ip
    while v[l % n] > half and ip - l < n:
        l -= 1
    return (r - l) * 0.05


def _truth_hermans(c, w, two, equatorial):
    a = np.arange(0.0, 360.0, 0.05)
    s = _wrapped_profile(a, c, w, two)
    v = s - s.min()
    axis = c + 90.0 if equatorial else c
    alpha = np.arange(0.0, 90.0001, 0.01)
    iv = np.interp(np.mod(axis + alpha, 360.0), a, v, period=360.0)
    ar = np.radians(alpha)
    den = np.trapezoid(iv * np.sin(ar), ar)
    cos2 = np.trapezoid(iv * np.sin(ar) * np.cos(ar) ** 2, ar) / den
    fn = (3 * cos2 - 1) / 2
    return -2.0 * fn if equatorial else fn


def gen_azimuth(rng, lvl):
    w = rng.uniform(10.0, 120.0)
    c = rng.uniform(20.0, 340.0)
    full = rng.random() < 0.6
    equatorial = rng.random() < 0.7
    A = 10 ** rng.uniform(1.0, 4.0)
    base = A * rng.uniform(0.0, 0.2)
    if full:
        npt = int(rng.integers(180, 721))
        a = np.linspace(0.0, 360.0, npt, endpoint=False)
    else:
        c = rng.uniform(60.0, 120.0)                     # peak well inside a 0-180 deg scan
        npt = int(rng.integers(90, 361))
        a = np.linspace(0.0, 180.0, npt, endpoint=False)
    two = full
    I = base + A * _wrapped_profile(a, c, w, two)
    sig = lvl * A
    In = I + rng.normal(0.0, sig, npt) if sig > 0 else I
    dphi = (360.0 if full else 180.0) / npt
    ks = max(1.0, 5.0 * npt / (360.0 if full else 180.0))    # points inside the +-2.5 deg smoothing window
    r = (sig / A) / math.sqrt(ks)                             # noise of the averaged profile relative to the peak
    tf = _truth_fwhm(c, w, two) if full else _truth_fwhm_half(c, w)
    # half-maximum crossing moves by sigma_s / slope (slope at HM = 1.386 A / w), two edges, plus baseline-minimum bias
    fwhm_tol = (Z * math.sqrt(2.0) + 2.5) * r * w / 1.386 + 0.7 * dphi + 0.5 + (0.0 if lvl else 0.0)
    # Gaussian fit SE: Jacobian of y0 + amp*peak(c,w) at the truth, noise sigma on the raw points
    pnum = np.array([base, A, c, w])
    modelf = lambda q: q[0] + q[1] * _wrapped_profile(a, q[2], q[3], two)
    se = param_se(num_jac(modelf, pnum), sig) if sig else np.zeros(4)
    checks = [Check("FWHM", tf, fwhm_tol),
              Check("Degree of orientation Π", (180.0 - tf) / 180.0 * 100.0, fwhm_tol / 1.8),
              Check("FWHM (Gaussian fit)", w, tol_from_se(se[3], lvl, w, 1e-3) + (0.0 if lvl else 1e-9)),
              # a two-peak (equatorial, full-circle) profile has peaks at c and c+180: either is the maximum
              Check("Peak position", 0.0, 1.0 + w * math.sqrt(2.5 * r / (4.0 * LN2)) + 1.0 * dphi,
                    getter=lambda res: _d180(res.value("Peak position"), c) if full else abs(res.value("Peak position") - c))]
    f_true = _truth_hermans(c, w, two, equatorial) if full else _truth_hermans_half(c, w, equatorial)
    herm = ("statistical limit, not a bias: the sin(alpha) weighting gives a narrow peak little weight, so the noise of the "
            "estimated floor (mean of points > 2 FWHM away, fibre_analysis.py Hermans block) moves f by more than the "
            "tolerance in a few noisy cases; the old minimum-based floor biased f by up to 0.5") if lvl > 0 else ""
    checks.append(Check("Hermans orientation factor f", f_true, 0.01 + 1.5 * (sig / A), defect=herm))
    return Case("azimuth", F.analyze_azimuthal_profile, (a, In),
                {"reflection": "equatorial" if equatorial else "meridional"}, checks, level=lvl)


def _truth_fwhm_half(c, w):
    """Single-peak profile scanned over 0-180 deg: baseline is the minimum inside the scan window."""
    a = np.arange(0.0, 180.0, 0.05)
    s = _wrapped_profile(a, c, w, False)
    k = int(round(5.0 / 0.05))
    # the analyser averages on a circular 1-degree grid from the data; its window stops at the scan edge
    kern = np.ones(k) / k
    sm = np.convolve(s, kern, mode="same")
    v = sm - s.min()
    ip = int(np.argmax(v))
    half = v[ip] / 2.0
    r = ip
    while r < a.size - 1 and v[r] > half:
        r += 1
    l = ip
    while l > 0 and v[l] > half:
        l -= 1
    return (r - l) * 0.05


def _truth_hermans_half(c, w, equatorial):
    a = np.arange(0.0, 180.0, 0.01)
    s = _wrapped_profile(a, c, w, False)
    v = s - s.min()
    axis = c + 90.0 if equatorial else c
    alpha = np.arange(0.0, 90.0001, 0.01)
    # alpha measured from the axis, folded onto 0..90; the scan covers 180 deg so both senses exist
    # the analyser bins both senses (axis+alpha and axis-alpha) together: average them
    iv = 0.5 * (np.interp(np.mod(axis + alpha, 180.0), a, v) + np.interp(np.mod(axis - alpha, 180.0), a, v))
    ar = np.radians(alpha)
    den = np.trapezoid(iv * np.sin(ar), ar)
    cos2 = np.trapezoid(iv * np.sin(ar) * np.cos(ar) ** 2, ar) / den
    fn = (3 * cos2 - 1) / 2
    return -2.0 * fn if equatorial else fn


# ---------------------------------------------------------------------------
# registry
# ---------------------------------------------------------------------------
GENERATORS: dict[str, Callable] = {
    "stress_strain": gen_stress_strain, "cyclic_tension": gen_cyclic, "sn_basquin": gen_basquin,
    "strain_life": gen_strain_life, "tga": gen_tga, "dsc": gen_dsc, "dsc_tg": gen_dsc_tg, "bet": gen_bet,
    "herschel_bulkley": gen_hb, "crossover": gen_crossover, "thermal_point": gen_thermal_point,
    "power_law": gen_power_law, "k_density": gen_k_density, "relaxation": gen_relaxation,
    "relaxation_auto": gen_relaxation_auto, "creep": gen_creep, "viscosity_cross": gen_viscosity_cross,
    "viscosity_power": gen_viscosity_powerlaw, "temperature_transient": gen_transient, "azimuth": gen_azimuth,
}
_SEED = {k: 1000 * (i + 1) for i, k in enumerate(GENERATORS)}


def make_case(analyser: str, level_idx: int, idx: int) -> Case:
    rng = np.random.default_rng([_SEED[analyser], level_idx, idx])
    return GENERATORS[analyser](rng, LEVELS[level_idx])


ALL_PARAMS = [pytest.param(a, li, i, id=f"{a}-noise{LEVELS[li] * 100:g}pct-case{i:02d}")
              for a in GENERATORS for li in range(len(LEVELS)) for i in range(N_CASES)]


@pytest.mark.parametrize("analyser,level_idx,idx", ALL_PARAMS)
def test_known_truth(analyser, level_idx, idx):
    case = make_case(analyser, level_idx, idx)
    out = evaluate(case)
    kind, msg = classify(case, out)
    if kind == "known":
        pytest.xfail(f"{analyser} case {idx} at noise {LEVELS[level_idx] * 100:g} %: {msg}")
    assert kind == "pass", f"{analyser} case {idx} at noise {LEVELS[level_idx] * 100:g} %: {msg}"


# ---------------------------------------------------------------------------
# edge cases: a correct answer or a clear ValueError, never a silent wrong number
# ---------------------------------------------------------------------------
def _ss_clean(E=1000.0, ey=2.0, eb=20.0, n=400):
    e = np.linspace(0, eb, n)
    s = np.where(e <= ey, E * e / 100.0, E * ey / 100.0 + 0.05 * E * (e - ey) / 100.0)
    return e, s


def _ss_E(E):
    return Check("Young's modulus", E, 1e-3 * E)


def _edge_cases() -> list[tuple[str, Case]]:
    rng = np.random.default_rng(777)
    out: list[tuple[str, Case]] = []
    add = lambda name, case: out.append((name, case))
    S = C.analyze_stress_strain
    # --- stress-strain
    e, s = _ss_clean()
    add("ss-two-points", Case("ss", S, (e[:2], s[:2]), expect="raises"))
    add("ss-empty", Case("ss", S, ([], []), expect="raises"))
    add("ss-length-mismatch", Case("ss", S, (e, s[:-1]), expect="raises"))
    add("ss-all-nan", Case("ss", S, (np.full(50, np.nan), np.full(50, np.nan)), expect="raises"))
    en, sn = e.copy(), s.copy()
    sn[[5, 50, 120]] = np.nan
    en[[7, 90]] = np.nan
    add("ss-scattered-nans", Case("ss", S, (en, sn), checks=[_ss_E(1000.0)]))
    add("ss-reversed", Case("ss", S, (e[::-1], s[::-1]), checks=[_ss_E(1000.0)]))
    perm = rng.permutation(e.size)
    add("ss-shuffled", Case("ss", S, (e[perm], s[perm]), checks=[_ss_E(1000.0)]))
    add("ss-duplicated-x", Case("ss", S, (np.repeat(e, 2), np.repeat(s, 2)), expect="either", checks=[_ss_E(1000.0)]))
    add("ss-unit-extreme-1kPa", Case("ss", S, (*_ss_clean(E=1e-3, ey=30, eb=300), ), checks=[_ss_E(1e-3)]))
    add("ss-unit-extreme-1TPa", Case("ss", S, (*_ss_clean(E=1e6, ey=1.0, eb=3.0), ), checks=[_ss_E(1e6)]))
    add("ss-few-points-12", Case("ss", S, (*_ss_clean(eb=4.0, n=12),), expect="either", checks=[Check("Young's modulus", 1000.0, 0.02 * 1000.0)]))
    add("ss-all-zero-stress", Case("ss", S, (e, np.zeros_like(e)), expect="either",
                                   checks=[Check("Young's modulus", 0.0, 1e-9)]))
    add("ss-negative-strain-offset", Case("ss", S, (e - 0.5, s), expect="either", checks=[_ss_E(1000.0)]))
    add("ss-inf", Case("ss", S, (np.append(e, np.inf), np.append(s, 1.0)), checks=[_ss_E(1000.0)]))
    # --- cyclic
    Cy = C.analyze_cyclic_tension
    add("cyc-two-points", Case("cyc", Cy, ([0, 1], [0, 1]), expect="raises"))
    add("cyc-nan-only", Case("cyc", Cy, (np.full(30, np.nan), np.full(30, np.nan)), expect="raises"))
    ec, sc = np.linspace(0, 100, 50), np.linspace(0, 5, 50)           # a monotonic pull: no unloading at all
    add("cyc-no-unloading", Case("cyc", Cy, (ec, sc), expect="either"))
    # --- S-N / strain-life
    add("sn-two-points", Case("sn", C.fit_sn_basquin, ([1e3, 1e5], [500, 400]), expect="raises"))
    add("sn-same-life", Case("sn", C.fit_sn_basquin, ([1e5] * 5, [500, 450, 400, 350, 300]), expect="raises"))
    add("sn-same-stress", Case("sn", C.fit_sn_basquin, ([1e3, 1e4, 1e5, 1e6], [400] * 4), expect="raises"))
    add("sn-zero-life", Case("sn", C.fit_sn_basquin, ([0, 1e4, 1e5, 1e6], [500, 400, 300, 200]), expect="raises"))
    add("sn-negative-stress", Case("sn", C.fit_sn_basquin, ([1e3, 1e4, 1e5, 1e6], [-500, 400, 300, 200]), expect="raises"))
    nn = np.array([1e3, 1e4, 1e5, 1e6, 1e7])
    sa = 900.0 * (2 * nn) ** -0.1
    add("sn-nan-row", Case("sn", C.fit_sn_basquin, (np.append(nn, np.nan), np.append(sa, 300.0)),
                           checks=[Check("Fatigue strength exponent b", -0.1, 1e-6)]))
    add("sn-unsorted", Case("sn", C.fit_sn_basquin, (nn[::-1], sa[::-1]),
                            checks=[Check("Fatigue strength exponent b", -0.1, 1e-6)]))
    add("sn-three-points-exact", Case("sn", C.fit_sn_basquin, (nn[:3], sa[:3]),
                                      checks=[Check("Fatigue strength exponent b", -0.1, 1e-6)]))
    add("sn-unit-extreme-GPa", Case("sn", C.fit_sn_basquin, (nn, sa * 1e6),
                                    checks=[Check("Fatigue strength exponent b", -0.1, 1e-6)]))
    add("sl-two-points", Case("sl", C.fit_strain_life, ([1e3, 1e4], [0.01, 0.008], [0.1, 0.05]), expect="raises"))
    add("sl-negative", Case("sl", C.fit_strain_life, ([1e3, 1e4, 1e5, 1e6], [0.01, 0.008, 0.006, -0.004],
                                                      [0.1, 0.05, 0.02, 0.01]), expect="either"))
    add("sl-length-mismatch", Case("sl", C.fit_strain_life, ([1e3, 1e4, 1e5], [0.01, 0.008], [0.1, 0.05, 0.02]), expect="raises"))
    # --- TGA
    T = np.linspace(25, 800, 600)
    w = 100 - 60 * logistic((T - 400) / 20)
    G = C.analyze_tga
    onset = [Check("Total mass loss", 100.0 - (100 - 60 * logistic((800 - 400) / 20)), 1e-3)]
    add("tga-two-points", Case("tga", G, (T[:2], w[:2]), expect="raises"))
    add("tga-reversed", Case("tga", G, (T[::-1], w[::-1]), checks=onset))
    add("tga-nan", Case("tga", G, (np.where(np.arange(600) % 97 == 3, np.nan, T), w), checks=onset))
    add("tga-duplicated-x", Case("tga", G, (np.repeat(T, 2), np.repeat(w, 2)), checks=onset))
    add("tga-isothermal-hold", Case("tga", G, (np.concatenate([T[:300], np.full(200, T[299]), T[300:]]),
                                               np.concatenate([w[:300], np.full(200, w[299]), w[300:]])),
                                    checks=[Check("Decomposition steps", 1.0, 0.0)]))
    add("tga-zero-start-weight", Case("tga", G, (T, w * 0.0), expect="raises"))
    add("tga-negative-weight", Case("tga", G, (T, -w), expect="raises"))
    add("tga-no-loss", Case("tga", G, (T, np.full(T.size, 100.0)), expect="either",
                            checks=[Check("Total mass loss", 0.0, 1e-9)]))
    add("tga-kelvin", Case("tga", G, (T + 273.15, w), checks=[Check("DTG peak 1", 400.0 + 273.15, 8.0)]))
    # --- DSC
    Td = np.arange(90.0, 150.0, 0.2)       # narrow scan: keeps the 5 %-of-points smoothing window under 1 peak sigma
    qd = -0.5 * np.exp(-0.5 * ((Td - 120.0) / 3.0) ** 2)
    dh = 0.5 * 3.0 * math.sqrt(2 * math.pi) / (10.0 / 60.0)
    D = C.analyze_dsc
    add("dsc-two-points", Case("dsc", D, (Td[:2], qd[:2]), expect="raises"))
    add("dsc-reversed", Case("dsc", D, (Td[::-1], qd[::-1]), checks=[Check("Melting enthalpy ΔHm", dh, 0.01 * dh)]))
    add("dsc-nan", Case("dsc", D, (Td, np.where(np.arange(Td.size) % 61 == 5, np.nan, qd)),
                        checks=[Check("Melting enthalpy ΔHm", dh, 0.02 * dh)]))
    add("dsc-endo-up-flag", Case("dsc", D, (Td, -qd), {"endotherm_up": True},
                                 checks=[Check("Melting enthalpy ΔHm", dh, 0.01 * dh)]))
    add("dsc-mW-with-mass", Case("dsc", D, (Td, qd * 5.0), {"sample_mass_mg": 5.0},
                                 checks=[Check("Melting enthalpy ΔHm", dh, 0.01 * dh)]))
    add("dsc-zero-rate", Case("dsc", D, (Td, qd), {"heating_rate": 0.0}, expect="raises"))
    add("dsc-negative-mass", Case("dsc", D, (Td, qd), {"sample_mass_mg": -2.0}, expect="raises"))
    add("dsc-flat-line", Case("dsc", D, (Td, np.zeros_like(Td)), expect="either",
                              checks=[Check("Transitions found", 0.0, 0.0)]))
    add("dsc-rate-doubles-dH-halves", Case("dsc", D, (Td, qd), {"heating_rate": 20.0},
                                           checks=[Check("Melting enthalpy ΔHm", dh / 2.0, 0.01 * dh)]))
    # --- BET
    B = C.analyze_sorption_bet
    xb = np.array([0.02, 0.05, 0.08, 0.12, 0.16, 0.20, 0.25, 0.30, 0.5, 0.8, 0.95, 0.99])
    vb = 100 * 50 * xb / ((1 - xb) * (1 + 49 * xb))
    surf100 = 100 * C.AVOGADRO * C.N2_CROSS_SECTION / C.MOLAR_VOLUME_STP
    bchk = [Check("BET surface area", surf100, 1e-6 * surf100), Check("BET C constant", 50.0, 1e-4)]
    add("bet-ok", Case("bet", B, (xb, vb), checks=bchk))
    add("bet-two-points", Case("bet", B, (xb[:2], vb[:2]), expect="raises"))
    add("bet-too-few-in-range", Case("bet", B, (xb[[0, 1, 2, 9, 10, 11]], vb[[0, 1, 2, 9, 10, 11]]), expect="raises"))
    add("bet-pressure-above-1", Case("bet", B, (np.append(xb, 1.2), np.append(vb, 300.0)), expect="raises"))
    add("bet-zero-pressure", Case("bet", B, (np.insert(xb, 0, 0.0), np.insert(vb, 0, 0.0)), expect="raises"))
    add("bet-desorption-appended", Case("bet", B, (np.concatenate([xb, xb[::-1][1:6]]),
                                                    np.concatenate([vb, vb[::-1][1:6] * 1.2])), checks=bchk))
    add("bet-high-to-low-needs-branch", Case("bet", B, (xb[::-1], vb[::-1]), expect="raises"))
    add("bet-high-to-low-declared", Case("bet", B, (xb[::-1], vb[::-1]), {"branch": "adsorption"}, checks=bchk))
    add("bet-nan-row", Case("bet", B, (np.append(xb, np.nan), np.append(vb, 5.0)), expect="either", checks=bchk))
    add("bet-type-I-unphysical", Case("bet", B, (xb, 100 * xb / (xb + 0.001)), expect="either"))
    add("bet-negative-volume", Case("bet", B, (xb, -vb), expect="raises"))
    add("bet-unit-extreme-small", Case("bet", B, (xb, vb * 1e-3),
                                       checks=[Check("BET surface area", surf100 * 1e-3, 1e-6 * surf100 * 1e-3)]))
    # --- rheology
    H = C.fit_herschel_bulkley
    gd = np.logspace(-1, 3, 25)
    add("hb-two-points", Case("hb", H, (gd[:2], gd[:2]), expect="raises"))
    add("hb-negative-rate", Case("hb", H, (np.append(gd, -1.0), np.append(5 + 2 * gd ** 0.6, 1.0)), expect="raises"))
    add("hb-nan", Case("hb", H, (gd, np.where(np.arange(25) == 4, np.nan, 5 + 2 * gd ** 0.6)),
                       checks=[Check("Flow index n", 0.6, 1e-3), Check("Yield stress τy", 5.0, 5e-3)]))
    add("hb-reversed", Case("hb", H, (gd[::-1], (5 + 2 * gd ** 0.6)[::-1]),
                            checks=[Check("Flow index n", 0.6, 1e-3)]))
    add("hb-constant-stress", Case("hb", H, (gd, np.full(25, 10.0)), expect="either",
                                   checks=[Check("Yield stress τy", 10.0, 0.5)]))
    add("hb-units-mPa", Case("hb", H, (gd, (5 + 2 * gd ** 0.6) * 1e-3),
                             checks=[Check("Yield stress τy", 5e-3, 5e-6), Check("Flow index n", 0.6, 1e-3)]))
    add("hb-units-large", Case("hb", H, (gd, (5 + 2 * gd ** 0.6) * 1e6),
                               checks=[Check("Yield stress τy", 5e6, 5e3), Check("Flow index n", 0.6, 1e-3)]))
    X = C.find_moduli_crossover
    xs = np.logspace(-1, 3, 30)
    add("xo-two-points", Case("xo", X, ([1, 2], [3, 2], [1, 2]), expect="raises"))
    add("xo-length-mismatch", Case("xo", X, (xs, xs, xs[:-1]), expect="raises"))
    add("xo-no-crossing", Case("xo", X, (xs, np.full(30, 100.0), np.full(30, 10.0)), expect="either",
                               checks=[Check("Flow point (G′ = G″)", float("nan"), 0.0)]))
    add("xo-negative-moduli", Case("xo", X, (xs, -np.full(30, 100.0), np.full(30, 10.0)), expect="raises"))
    add("xo-reversed", Case("xo", X, (xs[::-1], (100 / (1 + xs))[::-1], np.full(30, 10.0)[::-1]),
                            checks=[Check("Flow point (G′ = G″)", 9.0, 0.5)]))
    add("xo-nan-point", Case("xo", X, (xs, np.where(np.arange(30) == 3, np.nan, 100 / (1 + xs)), np.full(30, 10.0)),
                             checks=[Check("Flow point (G′ = G″)", 9.0, 0.5)]))
    # --- thermal point / scaling / k(rho)
    P = C.analyze_thermal_point
    add("tp-zero-k", Case("tp", P, (0.0, 0.1, 1000.0), expect="raises"))
    add("tp-negative-density", Case("tp", P, (20.0, -0.1, 1000.0), expect="raises"))
    add("tp-nan", Case("tp", P, (float("nan"), 0.1, 1000.0), expect="raises"))
    add("tp-inf", Case("tp", P, (float("inf"), 0.1, 1000.0), expect="raises"))
    add("tp-nan-thickness", Case("tp", P, (20.0, 0.1, 1000.0, float("nan")), expect="raises"))
    add("tp-extreme-aerogel", Case("tp", P, (12.0, 0.003, 1000.0, 30.0),
                                   checks=[Check("Thermal diffusivity", 12e-3 / (3.0 * 1000.0) * 1e6, 1e-9),
                                           Check("R-value", 30e-3 / 12e-3, 1e-9)]))
    PL = C.fit_power_law_scaling
    r5 = np.array([0.05, 0.08, 0.12, 0.2, 0.4])
    add("pl-two-points", Case("pl", PL, ([0.1, 0.2], [1.0, 3.0]), expect="raises"))
    add("pl-same-density", Case("pl", PL, ([0.1] * 5, [1, 2, 3, 4, 5]), expect="raises"))
    add("pl-zero-modulus", Case("pl", PL, (r5, [0.0, 1, 2, 3, 4]), expect="raises"))
    add("pl-negative-density", Case("pl", PL, ([-0.05, 0.08, 0.12, 0.2, 0.4], [1, 2, 3, 4, 5]), expect="raises"))
    add("pl-three-points", Case("pl", PL, (r5[:3], 3 * r5[:3] ** 2.5), checks=[Check("Scaling exponent n", 2.5, 1e-9)]))
    add("pl-nan", Case("pl", PL, (np.append(r5, np.nan), np.append(3 * r5 ** 2.5, 5.0)),
                       checks=[Check("Scaling exponent n", 2.5, 1e-9)]))
    add("pl-reversed", Case("pl", PL, (r5[::-1], (3 * r5 ** 2.5)[::-1]), checks=[Check("Scaling exponent n", 2.5, 1e-9)]))
    add("pl-unit-extreme", Case("pl", PL, (r5 * 1e3, 3e9 * r5 ** 2.5), checks=[Check("Scaling exponent n", 2.5, 1e-9)]))
    K = M.fit_k_vs_density
    add("kd-two-points", Case("kd", K, ([0.1, 0.2], [20, 25]), expect="raises"))
    add("kd-negative-k", Case("kd", K, ([0.1, 0.2, 0.3, 0.4], [-20, 25, 30, 35]), expect="raises"))
    add("kd-same-density", Case("kd", K, ([0.1] * 4, [20, 22, 24, 26]), expect="raises"))
    add("kd-nan", Case("kd", K, ([0.1, 0.2, 0.3, 0.4, np.nan], [20 + 0 * 1, 25, 30, 35, 40]),
                       checks=[Check("k slope (linear)", 50.0, 1e-6)]))
    # --- relaxation / creep
    Rx = MECH.analyze_relaxation
    tt = np.linspace(0, 100, 80)
    yy = 5 + 20 * np.exp(-tt / 12)
    add("rx-two-points", Case("rx", Rx, (tt[:2], yy[:2]), expect="raises"))
    add("rx-negative-time", Case("rx", Rx, (tt - 5, yy), expect="raises"))
    add("rx-zero-strain-step", Case("rx", Rx, (tt, yy), {"strain_pct": -3.0}, expect="raises"))
    add("rx-unknown-model", Case("rx", Rx, (tt, yy), {"model": "Zener-nonsense"}, expect="raises"))
    add("rx-reversed", Case("rx", Rx, (tt[::-1], yy[::-1]), {"model": "Standard linear solid"},
                            checks=[Check("Standard linear solid: tau", 12.0, 1e-3 * 12.0)]))
    add("rx-nan", Case("rx", Rx, (tt, np.where(np.arange(80) == 10, np.nan, yy)), {"model": "Standard linear solid"},
                       checks=[Check("Standard linear solid: tau", 12.0, 1e-3 * 12.0)]))
    add("rx-three-points", Case("rx", Rx, (tt[:3], yy[:3]), expect="either"))
    add("rx-ms-units", Case("rx", Rx, (tt * 1e-3, yy), {"model": "Standard linear solid"},
                            checks=[Check("Standard linear solid: tau", 12e-3, 1e-3 * 12e-3)]))
    Cr = MECH.analyze_creep
    yc = 0.02 * (1 - np.exp(-tt / 20))
    add("cr-two-points", Case("cr", Cr, (tt[:2], yc[:2]), expect="raises"))
    add("cr-negative-stress", Case("cr", Cr, (tt, yc), {"stress_mpa": -1.0}, expect="raises"))
    add("cr-reversed", Case("cr", Cr, (tt[::-1], yc[::-1]), {"model": "Kelvin–Voigt"},
                            checks=[Check("Kelvin–Voigt: tau", 20.0, 0.02)]))
    add("cr-nan", Case("cr", Cr, (tt, np.where(np.arange(80) == 10, np.nan, yc)), {"model": "Kelvin–Voigt"},
                       checks=[Check("Kelvin–Voigt: tau", 20.0, 0.02)]))
    # --- viscosity
    V = F.fit_viscosity_curve
    gv = np.logspace(-2, 3, 30)
    ev = 100.0 * gv ** -0.4
    add("vis-two-points", Case("vis", V, (gv[:2], ev[:2]), expect="raises"))
    add("vis-four-points", Case("vis", V, (gv[:4], ev[:4]), expect="either"))
    add("vis-narrow-range", Case("vis", V, (np.linspace(1, 2, 20), ev[:20]), expect="raises"))
    add("vis-negative", Case("vis", V, (gv, -ev), expect="raises"))
    add("vis-zero-rate-row", Case("vis", V, (np.append(gv, 0.0), np.append(ev, 5.0)),
                                  checks=[Check("Shear-thinning index", 0.6, 1e-6)], kwargs={"model": "Power law"}))
    add("vis-bad-model", Case("vis", V, (gv, ev), {"model": "Bingham"}, expect="raises"))
    add("vis-reversed", Case("vis", V, (gv[::-1], ev[::-1]), {"model": "Power law"},
                             checks=[Check("Shear-thinning index", 0.6, 1e-6)]))
    add("vis-nan", Case("vis", V, (gv, np.where(np.arange(30) == 3, np.nan, ev)), {"model": "Power law"},
                        checks=[Check("Shear-thinning index", 0.6, 1e-6)]))
    add("vis-unit-extreme-mPas", Case("vis", V, (gv, ev * 1e-3), {"model": "Power law"},
                                      checks=[Check("Shear-thinning index", 0.6, 1e-6)]))
    # --- transient / azimuth
    Tr = F.analyze_temperature_transient
    tr_t = np.arange(0, 120, 0.5)
    tr_y = 60 - 40 * np.exp(-tr_t / 15)
    add("tr-nine-points", Case("tr", Tr, (tr_t[:9], tr_y[:9]), expect="raises"))
    add("tr-reversed", Case("tr", Tr, (tr_t[::-1], tr_y[::-1]), checks=[Check("Time constant τ (exponential fit)", 15.0, 0.01)]))
    add("tr-nan", Case("tr", Tr, (tr_t, np.where(np.arange(tr_t.size) % 17 == 4, np.nan, tr_y)),
                       checks=[Check("Time constant τ (exponential fit)", 15.0, 0.01)]))
    add("tr-constant", Case("tr", Tr, (tr_t, np.full(tr_t.size, 25.0)), expect="either",
                            checks=[Check("Temperature change", 0.0, 1e-9)]))
    add("tr-same-time", Case("tr", Tr, (np.full(40, 3.0), np.linspace(20, 30, 40)), expect="raises"))
    add("tr-ms-timebase", Case("tr", Tr, (tr_t * 1e-3, tr_y), checks=[Check("Time constant τ (exponential fit)", 15e-3, 1e-5)]))
    Az = F.analyze_azimuthal_profile
    aa = np.arange(0, 360, 2.0)
    ii = 10 + 100 * _wrapped_profile(aa, 90.0, 30.0, True)
    add("az-nine-points", Case("az", Az, (aa[:9], ii[:9]), expect="raises"))
    add("az-narrow-scan", Case("az", Az, (np.linspace(0, 40, 40), np.linspace(1, 5, 40)), expect="raises"))
    add("az-zero-intensity", Case("az", Az, (aa, np.zeros_like(aa)), expect="raises"))
    add("az-bad-reflection", Case("az", Az, (aa, ii), {"reflection": "diagonal"}, expect="raises"))
    add("az-negative-angles", Case("az", Az, (aa - 360.0, ii), checks=[Check("Peak position", 90.0, 2.0)]))
    add("az-shifted-720", Case("az", Az, (aa + 720.0, ii), checks=[Check("Peak position", 90.0, 2.0)]))
    add("az-nan", Case("az", Az, (aa, np.where(np.arange(aa.size) == 10, np.nan, ii)), checks=[Check("Peak position", 90.0, 2.0)]))
    add("az-duplicated-angles", Case("az", Az, (np.repeat(aa, 3), np.repeat(ii, 3)), checks=[Check("Peak position", 90.0, 2.0),
                                                                                              Check("FWHM (Gaussian fit)", 30.0, 0.05)]))
    add("az-isotropic-flat", Case("az", Az, (aa, np.full(aa.size, 50.0)), expect="either"))
    add("az-peak-at-wrap", Case("az", Az, (aa, 10 + 100 * _wrapped_profile(aa, 359.0, 30.0, True)),
                                checks=[Check("Peak position (mod 180)", 0.0, 2.0, getter=lambda r: _d180(r.value("Peak position"), 359.0)),
                                        Check("FWHM (Gaussian fit)", 30.0, 0.05)]))
    return out


EDGE = _edge_cases()


@pytest.mark.parametrize("name,case", EDGE, ids=[n for n, _ in EDGE])
def test_edge_case(name, case):
    out = evaluate(case)
    msg = verdict(case, out)
    assert msg is None, f"{name}: {msg}"
