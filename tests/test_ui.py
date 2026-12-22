"""Measurements, figures and a headless run of the interface."""
from __future__ import annotations

import numpy as np
import pytest

from aerolab.core import measurements as M
from aerolab.io import readers as R
from aerolab.viz import figures as F, style as S


# ------------------------------------------------------------------ measurements
def test_registry_is_well_formed():
    assert len(M.MEASUREMENTS) >= 11
    ids = [m.id for m in M.MEASUREMENTS]
    assert len(ids) == len(set(ids))
    for measurement in M.MEASUREMENTS:
        assert measurement.channels, measurement.id
        assert measurement.summary and measurement.reference
        assert callable(measurement.analyser)
        for plot in measurement.plots:
            assert plot.series, f"{measurement.id}/{plot.id} has no series"
            assert plot.xscale in ("linear", "log")
            assert plot.yscale in ("linear", "log")


def test_every_measurement_has_its_demo_file(samples_dir):
    for measurement in M.MEASUREMENTS:
        assert (samples_dir / measurement.sample).exists(), measurement.sample


def test_every_demo_file_is_detected_as_its_own_measurement(samples_dir):
    """A tag on a new measurement must not steal another's file (e.g. "thermal" in thermal_samples.csv)."""
    from aerolab.io import readers as R
    from aerolab.ui.pages.data import _index_of, _match_score, _name_score
    for owner in {m.sample: m for m in M.MEASUREMENTS}:
        ds = R.read_any(samples_dir / owner)[0]
        scores = {m.id: _match_score(m, ds) + _name_score(m, ds.name) for m in M.MEASUREMENTS}
        best = max(scores, key=lambda k: (scores[k], -_index_of(k)))
        assert best in {m.id for m in M.MEASUREMENTS if m.sample == owner}, (owner, best)


def test_column_matching_skips_irrelevant_columns():
    measurement = M.get("stress_strain")
    mapping = measurement.match_columns(["Time (s)", "Tensile strain (%)",
                                         "Tensile stress (MPa)"])
    assert mapping["strain_pct"] == 1 and mapping["stress_mpa"] == 2


def test_column_matching_does_not_let_one_channel_steal_another():
    measurement = M.get("crossover")
    mapping = measurement.match_columns(["Shear stress (Pa)", "G' (Pa)", "G'' (Pa)"])
    assert mapping["g_storage"] == 1 and mapping["g_loss"] == 2


def test_missing_required_column_is_refused():
    measurement = M.get("stress_strain")
    with pytest.raises(ValueError, match="missing required"):
        measurement.run({"strain_pct": np.linspace(0, 10, 20)})


def test_measurement_search():
    assert [m.id for m in M.search("fatigue")]
    assert M.search("") == list(M.MEASUREMENTS)


# ------------------------------------------------------------------------ figures
def test_palette_is_distinct_and_valid():
    for name, colours in S.PALETTES.items():
        assert len(colours) >= 6, name
        assert len(set(colours)) == len(colours), f"{name} repeats a colour"
        for colour in colours:
            assert colour.startswith("#") and len(colour) == 7, f"{name}: {colour}"


def test_neighbouring_series_differ_in_shape_and_colour():
    styles = [S.style_for(i, "data") for i in range(6)]
    assert len({s.colour for s in styles}) == 6
    for a, b in zip(styles, styles[1:]):
        assert a.symbol != b.symbol


def test_origin_symbol_interior_is_filled_for_filled_series():
    """Origin's enum is 0 = filled, 1 = open — the opposite of originpro's docstring."""
    filled = S.style_for(0, "data")
    assert filled.filled is True
    assert filled.origin_symbol_interior == 0
    open_style = S.SeriesStyle("#0072B2", "circle", "none", 0, 6, False)
    assert open_style.origin_symbol_interior == 1


def test_fit_borrows_its_parent_colour(analysed):
    measurement = M.get("strain_life")
    plot = measurement.plots[0]
    data = F.build_plot_data(plot, analysed["strain_life"])
    by_label = dict(zip(data.labels, data.styles))
    assert by_label["Elastic branch"].colour == by_label["Elastic, measured"].colour
    assert by_label["Plastic branch"].colour == by_label["Plastic, measured"].colour
    assert by_label["Elastic branch"].colour != by_label["Plastic branch"].colour


def test_log_axis_falls_back_when_data_is_not_positive():
    from aerolab.core.curves import AnalysisResult
    from aerolab.core.measurements import Plot, Series
    plot = Plot("p", "t", "x", "", "y", "", (Series("d", "d", "scatter"),),
                xscale="log", yscale="log")
    result = AnalysisResult("x", [], {"d": (np.array([-1.0, 1, 2]), np.array([1.0, 2, 3]))})
    assert F.build_plot_data(plot, result).xscale == "linear"


def test_every_plot_renders_in_both_themes(analysed):
    for measurement in M.MEASUREMENTS:
        result = analysed[measurement.id]
        if isinstance(result, list):
            continue
        for plot in measurement.plots:
            for theme in ("light", "dark"):
                data = F.build_plot_data(plot, result, theme=theme)
                assert not data.is_empty, f"{measurement.id}/{plot.id}"
                figure = F.render_figure(data, theme=theme)
                assert figure.axes


def test_figure_saves_to_disk(tmp_path, analysed):
    measurement = M.get("stress_strain")
    data = F.build_plot_data(measurement.plots[0], analysed["stress_strain"])
    figure = F.render_figure(data)
    path = F.save_figure(figure, tmp_path / "fig.png", dpi="screen")
    assert path.exists() and path.stat().st_size > 5_000


def test_free_corners_avoids_the_data(analysed):
    """A rising curve fills the lower-left and upper-right; boxes belong elsewhere."""
    from aerolab.core.curves import AnalysisResult
    from aerolab.core.measurements import Plot, Series
    x = np.linspace(0, 10, 200)
    plot = Plot("p", "t", "x", "", "y", "", (Series("d", "d", "line"),))
    result = AnalysisResult("x", [], {"d": (x, x)})
    corners = F.free_corners(F.build_plot_data(plot, result))
    assert corners[0] in ("upper left", "lower right")


# --------------------------------------------------------------------- interface
def test_session_undo_redo(qapp):
    from aerolab.ui.state import Session
    from aerolab.core.curves import AnalysisResult

    session = Session()
    assert not session.can_undo() and not session.can_redo()

    measurement = M.get("stress_strain")
    empty = AnalysisResult("stress_strain", [], {})
    session.add_run("a", measurement, empty)
    session.add_run("b", measurement, empty)
    assert len(session.runs) == 2 and session.can_undo()
    assert "b" in session.undo_label()

    session.undo()
    assert [r.sample for r in session.runs] == ["a"]
    session.undo()
    assert not session.runs and session.can_redo()
    session.redo()
    assert [r.sample for r in session.runs] == ["a"]

    session.add_run("c", measurement, empty)               # a new action clears the tail
    assert not session.can_redo()


def test_session_save_and_load(qapp, tmp_path, analysed):
    from aerolab.ui.state import Session

    session = Session()
    for measurement in M.MEASUREMENTS:
        result = analysed[measurement.id]
        if not isinstance(result, list):
            session.add_run(measurement.sample, measurement, result)
    before = len(session.runs)

    path = session.save_project(tmp_path / "s.aerolab")
    assert path.exists()

    reopened = Session()
    assert reopened.load_project(path) == before
    assert len(reopened.runs) == before
    assert reopened.runs[0].result.metrics


def test_main_window_visits_every_page(qapp):
    from aerolab.ui.app import MainWindow
    from aerolab.ui.state import Session

    errors: list[str] = []
    session = Session()
    session.status.connect(lambda m, level: errors.append(m) if level == "error" else None)

    window = MainWindow(session)
    window.show()
    qapp.processEvents()

    window.pages["data"].load_samples()
    qapp.processEvents()
    assert len(session.datasets) >= 11

    data_page = window.pages["data"]
    for i in range(len(session.datasets)):
        data_page.file_list.setCurrentRow(i)
        qapp.processEvents()
        if data_page.btn_analyse.isEnabled():
            data_page.analyse_current()
        qapp.processEvents()
    assert len(session.runs) >= 10
    assert not errors, errors[:3]

    for theme in ("dark", "light"):
        session.set_setting("theme", theme)
        for key in window.pages:
            window.go_to(key)
            qapp.processEvents()
            assert window.stack.currentWidget() is window.pages[key]

    window.close()


def test_about_page_carries_the_author_details(qapp):
    from aerolab.ui.pages.about import AboutPage, AUTHOR, EMAIL, LAB
    from aerolab.ui.state import Session

    page = AboutPage(Session())
    qapp.processEvents()
    text = " ".join(label.text() for label in page.findChildren(type(page._title)))
    assert AUTHOR in text
    assert EMAIL in text
    assert LAB in text


def test_application_icon_has_every_taskbar_size(qapp):
    from aerolab.ui.app import _app_icon, app_pixmap

    icon = _app_icon()
    assert not icon.isNull()
    sizes = {s.width() for s in icon.availableSizes()}
    assert {16, 32, 48, 256} <= sizes, f"missing taskbar sizes, got {sorted(sizes)}"
    assert not app_pixmap(64).isNull()


def test_help_and_file_menu_actions_do_not_raise(qapp, monkeypatch):
    """These slots are never reached by a page-visit test, and one of them once crashed."""
    from PySide6.QtWidgets import QFileDialog, QMessageBox
    from aerolab.ui.app import MainWindow
    from aerolab.ui.state import Session

    monkeypatch.setattr(QMessageBox, "about", staticmethod(lambda *a, **k: None))
    monkeypatch.setattr(QFileDialog, "getOpenFileName", staticmethod(lambda *a, **k: ("", "")))
    monkeypatch.setattr(QFileDialog, "getOpenFileNames", staticmethod(lambda *a, **k: ([], "")))
    monkeypatch.setattr(QFileDialog, "getSaveFileName", staticmethod(lambda *a, **k: ("", "")))
    monkeypatch.setattr(QFileDialog, "getExistingDirectory", staticmethod(lambda *a, **k: ""))

    window = MainWindow(Session())
    window.show()
    qapp.processEvents()
    window.show_about()
    window.open_guide()
    window.save_session()
    window.open_session()
    window.undo()
    window.redo()
    window.toggle_theme()
    window.close()


def test_every_command_palette_entry_is_callable(qapp, monkeypatch):
    from PySide6.QtWidgets import QFileDialog, QMessageBox
    from aerolab.ui.app import MainWindow
    from aerolab.ui.state import Session
    from aerolab.ui.widgets import CommandPalette

    monkeypatch.setattr(QMessageBox, "about", staticmethod(lambda *a, **k: None))
    for name in ("getOpenFileName", "getSaveFileName"):
        monkeypatch.setattr(QFileDialog, name, staticmethod(lambda *a, **k: ("", "")))
    monkeypatch.setattr(QFileDialog, "getOpenFileNames", staticmethod(lambda *a, **k: ([], "")))
    monkeypatch.setattr(QFileDialog, "getExistingDirectory", staticmethod(lambda *a, **k: ""))

    window = MainWindow(Session())
    window.show()
    qapp.processEvents()
    window.show_palette()
    palette = [w for w in qapp.topLevelWidgets() if isinstance(w, CommandPalette)][-1]
    commands = list(palette._commands)
    palette.close()
    assert len(commands) >= 20

    slow = {"Load demo datasets", "Analyse all imported datasets", "Re-run validation"}
    for label, _group, fn in commands:
        if label in slow:
            continue
        fn()
        qapp.processEvents()
    window.close()


def test_calculator_computes_every_equation_from_its_defaults(qapp):
    from aerolab.ui.pages import CalculatorPage
    from aerolab.ui.state import Session

    page = CalculatorPage(Session())
    blank = []
    for i in range(page.eq_list.count()):
        page.eq_list.setCurrentRow(i)
        qapp.processEvents()
        if page.result_label.text() == "—":
            blank.append(page.eq_list.item(i).text().split("\n")[0])
    assert not blank, f"these equations showed no result: {blank}"


def test_analyse_all_runs_every_demo_and_skips_unidentified(qapp, tmp_path):
    from aerolab.ui.app import MainWindow
    from aerolab.ui.state import Session

    messages: list[tuple[str, str]] = []
    session = Session()
    session.status.connect(lambda m, level: messages.append((m, level)))
    window = MainWindow(session)
    data_page = window.pages["data"]
    data_page.load_samples()
    n_demo = len(session.datasets)
    odd = tmp_path / "mystery.csv"
    odd.write_text("a,b\n1,2\n2,3\n3,5\n4,4\n", encoding="utf-8")
    from aerolab.io import readers as R
    session.add_datasets(R.read_any(odd))
    qapp.processEvents()
    data_page.analyse_all()
    qapp.processEvents()
    assert not [m for m, level in messages if level == "error"], messages
    assert all(r.dataset_name != "mystery" for r in session.runs)
    assert len({r.dataset_name for r in session.runs}) >= n_demo - 1
    window.close()


def test_calculator_converts_a_temperature_uncertainty(qapp):
    from aerolab.core import equations as E
    from aerolab.ui.app import MainWindow
    from aerolab.ui.state import Session

    window = MainWindow(Session())
    calc = window.pages["calculator"]
    calc._show_equation(E.get("mean_free_path"))
    value_edit, unit_combo, sigma_edit = calc._inputs["T"]
    unit_combo.setCurrentText("°F")
    value_edit.setText("77")
    sigma_edit.setText("9")                 # 9 °F = 5 K
    qapp.processEvents()
    text = calc.result_label.text()
    assert "±" in text, text
    value, sigma = (float(t.split()[0]) for t in text.split("±"))
    assert abs(sigma / value - 5 / 298.15) < 0.02
    window.close()


def test_plot_merge_keeps_every_series(analysed):
    from types import SimpleNamespace
    from aerolab.core import measurements as M
    from aerolab.ui.pages.plots import _merge

    m = M.get("strain_life")
    run = SimpleNamespace(sample="S1", result=analysed["strain_life"])
    merged, _roles = _merge([run, run], m.plots[0], show_fits=False)
    # two data series per run, two runs with the same name: four distinct curves
    assert len(merged) == 4
    # a generated "S1 (2)" must not swallow a run that is really called "S1 (2)"
    other = SimpleNamespace(sample="S1 (2)", result=analysed["strain_life"])
    merged, _roles = _merge([run, run, other], m.plots[0], show_fits=False)
    assert len(merged) == 6


def test_graphs_shade_the_range_the_analysis_used(analysed):
    from aerolab.core import measurements as M
    from aerolab.viz import figures as F

    for mid, pid in (("stress_strain", "curve"), ("sorption", "bet"), ("dsc", "dsc")):
        plot = next(p for p in M.get(mid).plots if p.id == pid)
        spans = F.build_plot_data(plot, analysed[mid]).spans
        assert spans and all(hi > lo for lo, hi, _ in spans), mid


def test_text_on_coloured_backgrounds_meets_wcag_aa():
    from aerolab.ui.theme import colours

    def lum(h):
        r, g, b = (int(h.lstrip("#")[i:i + 2], 16) / 255 for i in (0, 2, 4))
        f = lambda c: c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4  # noqa: E731
        return 0.2126 * f(r) + 0.7152 * f(g) + 0.0722 * f(b)

    def ratio(a, b):
        la, lb = sorted((lum(a), lum(b)), reverse=True)
        return (la + 0.05) / (lb + 0.05)

    for theme in ("light", "dark"):
        c = colours(theme)
        assert ratio(c["on_accent"], c["accent"]) >= 4.5, theme
        for bg in ("bg", "raised", "surface", "field"):
            for fg in ("fg", "muted", "accent_text"):
                assert ratio(c[fg], c[bg]) >= 4.5, (theme, fg, bg)
            # Outlines and focus rings are UI components: 3:1 (WCAG 1.4.11).
            for ui in ("control", "accent"):
                assert ratio(c[ui], c[bg]) >= 3.0, (theme, ui, bg)
        assert ratio(c["rail_heading"], c["rail"]) >= 4.5, theme


def test_mapping_table_keeps_only_the_current_pickers(qapp):
    from PySide6.QtWidgets import QComboBox
    from aerolab.ui.app import MainWindow
    from aerolab.ui.state import Session

    window = MainWindow(Session())
    window.show()
    window.go_to("data")
    page = window.pages["data"]
    page.load_samples()
    page.analyse_all()
    qapp.processEvents()
    current = {page.map_table.cellWidget(r, 1) for r in range(page.map_table.rowCount())}
    stale = [w for w in page.map_table.findChildren(QComboBox)
             if w not in current and not w.isHidden()]
    assert not stale
    window.close()


def test_origin_exports_reuse_one_thread(qapp, tmp_path, monkeypatch):
    """Origin's COM objects belong to the thread that made them, so a session kept open
    after one export must be reached from that same thread by the next one."""
    import time
    from PySide6.QtWidgets import QFileDialog
    from aerolab.ui.app import MainWindow
    from aerolab.ui.state import Session

    session = Session()
    window = MainWindow(session)
    data = window.pages["data"]
    data.load_samples()
    data.analyse_all()
    export = window.pages["export"]
    export.refresh()
    monkeypatch.setattr(QFileDialog, "getExistingDirectory",
                        staticmethod(lambda *a, **k: str(tmp_path)))
    threads = []
    for _ in range(2):
        export.export_origin(force_script=True)      # no Origin here: LabTalk package
        threads.append(export._thread)
        deadline = time.time() + 60
        while export.is_busy() and time.time() < deadline:
            qapp.processEvents()
            time.sleep(0.02)
        assert not export.is_busy()
    assert threads[0] is threads[1] and threads[0].isRunning()
    assert any(tmp_path.rglob("*.ogs"))
    assert export.wait_for_export()
    window.close()


def test_option_editor_reports_entries_that_are_not_numbers(qapp):
    from aerolab.core.measurements import Option
    from aerolab.ui.widgets import OptionEditor

    opts = [Option("offset", "Offset", "float", 0.2), Option("window", "Window", "range", None)]
    ed = OptionEditor(opts)
    assert ed.invalid() == []
    ed._editors["offset"][1].setText("0,2x")
    ed._editors["window"][1].setText("1, 2")
    bad = ed.invalid()
    assert [(b[0], b[1]) for b in bad] == [("Offset", "0,2x")]


def test_drop_zone_opens_the_file_dialog_from_the_keyboard(qapp):
    from PySide6.QtCore import QEvent, Qt
    from PySide6.QtGui import QKeyEvent
    from aerolab.ui.widgets import DropZone

    zone = DropZone()
    hits = []
    zone.clicked.connect(lambda: hits.append(1))
    zone.keyPressEvent(QKeyEvent(QEvent.KeyPress, Qt.Key_Return, Qt.NoModifier))
    assert hits == [1] and zone.focusPolicy() == Qt.StrongFocus


def test_undo_shortcut_is_not_ambiguous_and_pages_show_their_keys(qapp):
    from PySide6.QtGui import QKeySequence, QShortcut
    from aerolab.ui.app import MainWindow

    w = MainWindow()
    keys = [s.key().toString() for s in w.findChildren(QShortcut)]
    assert QKeySequence(QKeySequence.Undo).toString() not in keys    # owned by the Edit action only
    assert w.action_undo.shortcut() == QKeySequence(QKeySequence.Undo)
    assert any(s.toString() == "Ctrl+Y" for s in w.action_redo.shortcuts())
    assert not any(t.tabKeyNavigation() for t in w.findChildren(type(w.findChild(__import__(
        "PySide6.QtWidgets", fromlist=["QTableWidget"]).QTableWidget))))
    w.close()


def test_step_progress_stops_on_cancel(qapp):
    from aerolab.ui.widgets import StepProgress

    progress = StepProgress(None, "Working", 5)
    done = []
    for i in range(5):
        if i == 2:
            progress.dialog.cancel()
        if not progress.step(i, f"step {i}"):
            break
        done.append(i)
    progress.done()
    assert done == [0, 1] and progress.cancelled
