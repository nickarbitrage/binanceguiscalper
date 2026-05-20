"""Main GUI window — professional Binance breakout scalping terminal."""
from __future__ import annotations

import asyncio
import collections
import importlib
import time
import warnings
from typing import Any

_HAS_PYQTGRAPH = (
    importlib.util.find_spec("pyqtgraph") is not None
    and importlib.util.find_spec("numpy") is not None
)
if _HAS_PYQTGRAPH:
    import numpy as np
    import pyqtgraph as pg
else:
    np = None
    pg = None
    warnings.warn("pyqtgraph/numpy not found — chart disabled")

from PyQt6.QtCore import QObject, QSize, Qt, pyqtSignal
from PyQt6.QtGui import QFont, QColor
from PyQt6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QFormLayout,
    QFrame,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMainWindow,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QSlider,
    QSpinBox,
    QSplitter,
    QVBoxLayout,
    QWidget,
)

from scalpbot.config.settings import SETTINGS_PATH, Settings
from scalpbot.exchange.binance_client import BinanceClient
from scalpbot.feeds.symbol_loader import _FALLBACK_SYMBOLS, fetch_binance_symbols
from scalpbot.strategy.breakout_engine import BreakoutEngine, EngineStatus
from scalpbot.utils.logger import Logger


class _StatusBridge(QObject):
    status = pyqtSignal(object)


DARK_QSS = """
QWidget {
    background-color: #151515;
    color: #b0b0b0;
    font-size: 9pt;
}
QLineEdit, QSpinBox, QDoubleSpinBox, QComboBox, QPlainTextEdit {
    background-color: #1c1c1c;
    color: #c0c0c0;
    border: 1px solid #2a2a2a;
    border-radius: 2px;
    padding: 3px 6px;
    selection-background-color: #3a5a6a;
}
QSpinBox::up-button, QDoubleSpinBox::up-button {
    background-color: #222;
    border: 1px solid #333;
    border-radius: 1px;
    border-bottom: none;
    width: 14px;
    subcontrol-origin: border;
    subcontrol-position: top right;
}
QSpinBox::down-button, QDoubleSpinBox::down-button {
    background-color: #222;
    border: 1px solid #333;
    border-radius: 1px;
    border-top: none;
    width: 14px;
    subcontrol-origin: border;
    subcontrol-position: bottom right;
}
QSpinBox::up-arrow, QDoubleSpinBox::up-arrow {
    width: 6px; height: 6px;
    image: none;
    border-left: 3px solid transparent;
    border-right: 3px solid transparent;
    border-bottom: 4px solid #666;
}
QSpinBox::down-arrow, QDoubleSpinBox::down-arrow {
    width: 6px; height: 6px;
    image: none;
    border-left: 3px solid transparent;
    border-right: 3px solid transparent;
    border-top: 4px solid #666;
}
QSpinBox::up-button:hover, QDoubleSpinBox::up-button:hover { background-color: #333; }
QSpinBox::down-button:hover, QDoubleSpinBox::down-button:hover { background-color: #333; }
QSpinBox::up-arrow:hover, QDoubleSpinBox::up-arrow:hover { border-bottom-color: #aaa; }
QSpinBox::down-arrow:hover, QDoubleSpinBox::down-arrow:hover { border-top-color: #aaa; }
QSpinBox::up-button:disabled, QDoubleSpinBox::up-button:disabled { background-color: #181818; }
QSpinBox::down-button:disabled, QDoubleSpinBox::down-button:disabled { background-color: #181818; }
QSpinBox::up-arrow:disabled, QDoubleSpinBox::up-arrow:disabled { border-bottom-color: #333; }
QSpinBox::down-arrow:disabled, QDoubleSpinBox::down-arrow:disabled { border-top-color: #333; }
QPlainTextEdit {
    font-family: "Cascadia Mono", "Consolas", "Liberation Mono", monospace;
    font-size: 8pt;
    line-height: 1.2;
}
QComboBox::drop-down { border: 0px; width: 20px; }
QPushButton {
    background-color: #2a2a2a;
    color: #b0b0b0;
    border: 1px solid #3a3a3a;
    padding: 4px 14px;
    border-radius: 3px;
    font-size: 9pt;
}
QPushButton:hover { background-color: #383838; }
QPushButton:disabled { background-color: #181818; color: #444; border-color: #222; }
QPushButton#start_btn { background-color: #1a3a2a; border-color: #2a5a3a; color: #8ab8a0; }
QPushButton#start_btn:hover { background-color: #2a5a3a; }
QPushButton#stop_btn { background-color: #3a1a1a; border-color: #5a2a2a; color: #b88888; }
QPushButton#stop_btn:hover { background-color: #5a2a2a; }
QPushButton#force_buy { background-color: #222; border-color: #3a3a3a; color: #999; }
QPushButton#force_close { background-color: #222; border-color: #3a3a3a; color: #999; }
QPushButton#pause_btn { background-color: #2a2a1a; border-color: #4a4a2a; color: #b0a080; }
QCheckBox { spacing: 5px; }
QGroupBox {
    border: 1px solid #282828;
    border-radius: 3px;
    margin-top: 6px;
    padding-top: 14px;
    font-size: 8pt;
    color: #777;
}
QGroupBox::title {
    subcontrol-origin: margin;
    left: 8px;
    padding: 0 4px;
}
QSplitter::handle { background: #222; width: 1px; }
QScrollBar:vertical { background: #151515; width: 7px; margin: 0; }
QScrollBar::handle:vertical { background: #2e2e2e; min-height: 18px; border-radius: 3px; }
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0; }
QToolTip {
    background-color: #222;
    color: #c0c0c0;
    border: 1px solid #3a3a3a;
    padding: 4px 8px;
    font-size: 8pt;
}
"""


class MetricLabel(QLabel):
    def __init__(self, label: str, value: str = "---", color: str = "#b0b0b0") -> None:
        super().__init__()
        self._label_text = label
        self._value = value
        self._color = color
        self._update_text()

    def set_value(self, value: str, color: str | None = None) -> None:
        self._value = value
        if color:
            self._color = color
        self._update_text()

    def _update_text(self) -> None:
        self.setText(
            f'<span style="color:#555; font-size:7pt;">{self._label_text}</span><br>'
            f'<span style="color:{self._color}; font-size:9pt; font-weight:bold;">{self._value}</span>'
        )
        self.setTextFormat(Qt.TextFormat.RichText)


class CompactStateWidget(QWidget):
    def __init__(self) -> None:
        super().__init__()
        layout = QHBoxLayout(self)
        layout.setContentsMargins(8, 2, 8, 2)
        layout.setSpacing(10)

        self.state_label = QLabel("IDLE")
        self.state_label.setStyleSheet(
            "color:#555; font-weight:bold; font-size:10pt; font-family:monospace;"
        )
        layout.addWidget(self.state_label)

        self.armed_label = QLabel("READY:NO")
        self.armed_label.setStyleSheet("color:#444; font-size:8pt; font-family:monospace;")
        layout.addWidget(self.armed_label)

        self.timer_label = QLabel("")
        self.timer_label.setStyleSheet("color:#444; font-size:8pt; font-family:monospace;")
        layout.addWidget(self.timer_label)

        layout.addStretch()

    def set_state(self, state: str, ready: bool = False, timer: str = "") -> None:
        state_display = state.upper().replace("_", " ")
        colors = {
            "idle": "#555",
            "watching": "#5a8a7a",
            "entering": "#8ab8d0",
            "in position": "#5a9a7a",
            "cooldown": "#8a7a5a",
        }
        color = colors.get(state, "#555")
        self.state_label.setText(state_display)
        self.state_label.setStyleSheet(
            f"color:{color}; font-weight:bold; font-size:10pt; font-family:monospace;"
        )

        ready_color = "#5a8a6a" if ready else "#444"
        self.armed_label.setText(f"READY:{'YES' if ready else 'NO'}")
        self.armed_label.setStyleSheet(f"color:{ready_color}; font-size:8pt; font-family:monospace;")

        self.timer_label.setText(timer)
        self.timer_label.setStyleSheet(f"color:#555; font-size:8pt; font-family:monospace;")


class FilterDebugWidget(QWidget):
    def __init__(self) -> None:
        super().__init__()
        layout = QHBoxLayout(self)
        layout.setContentsMargins(6, 1, 6, 1)
        layout.setSpacing(4)
        self._labels: dict[str, QLabel] = {}
        for fname in (
            "proximity", "breakout", "tape", "buy_delta",
            "imbalance", "velocity", "multi_tick", "cluster",
        ):
            lbl = QLabel(f"{fname}:---")
            lbl.setStyleSheet("color:#444; font-size:7pt; font-family:monospace; padding:0 4px;")
            lbl.setMinimumWidth(72)
            lbl.setMaximumHeight(16)
            self._labels[fname] = lbl
            layout.addWidget(lbl)

    def update_filters(self, filters: dict[str, tuple[bool, str, str]] | None) -> None:
        if not filters:
            for lbl in self._labels.values():
                lbl.setText("---")
                lbl.setStyleSheet("color:#444; font-size:7pt; font-family:monospace; padding:0 4px;")
            return
        for fname, (passed, current, required) in filters.items():
            lbl = self._labels.get(fname)
            if lbl is None:
                continue
            status = "+" if passed else "-"
            if passed:
                color = "#6a8a6a"
            elif "neutral" in required or "disabled" in required:
                color = "#555"
            else:
                color = "#9a5a4a"
            lbl.setText(f"{fname}:{status}{current}")
            lbl.setStyleSheet(f"color:{color}; font-size:7pt; font-family:monospace; padding:0 4px;")
            lbl.setToolTip(f"required: {required}")


class BehavioralBar(QWidget):
    """Compact behavioral analytics bar — adaptive confidence, trap risk, similarity, evolution."""

    SEQUENCE_COLORS = {
        "ATTACK": "#c8a060",
        "PULLBACK": "#8a6a5a",
        "RECLAIM": "#5a8a7a",
        "COMPRESSION": "#6a8a8a",
        "ACCELERATION": "#8ac8a0",
        "READY": "#5a9a6a",
        "BREAKOUT": "#5ac8a0",
        "FAILED_BREAKOUT": "#c85a5a",
        "CANDIDATE": "#8ab8d0",
    }

    def __init__(self) -> None:
        super().__init__()
        self.setMaximumHeight(32)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(6, 1, 6, 1)
        layout.setSpacing(6)

        # Adaptive confidence gauge
        self.conf_gauge = QLabel("A-CONF:---")
        self.conf_gauge.setStyleSheet("color:#555; font-size:7pt; font-family:monospace;")
        layout.addWidget(self.conf_gauge)

        # Quality prediction
        self.quality_label = QLabel("QUAL:---")
        self.quality_label.setStyleSheet("color:#555; font-size:7pt; font-family:monospace;")
        layout.addWidget(self.quality_label)

        # Fake breakout risk
        self.fake_risk_label = QLabel("FAKE:---")
        self.fake_risk_label.setStyleSheet("color:#555; font-size:7pt; font-family:monospace;")
        layout.addWidget(self.fake_risk_label)

        # Trap suppression
        self.trap_label = QLabel("TRAP:---")
        self.trap_label.setStyleSheet("color:#555; font-size:7pt; font-family:monospace;")
        layout.addWidget(self.trap_label)

        # Evolution trend
        self.evo_label = QLabel("EVO:---")
        self.evo_label.setStyleSheet("color:#555; font-size:7pt; font-family:monospace;")
        layout.addWidget(self.evo_label)

        # Live evolution score
        self.live_score_label = QLabel("LIVE:---")
        self.live_score_label.setStyleSheet("color:#555; font-size:7pt; font-family:monospace;")
        layout.addWidget(self.live_score_label)

        # Pattern memory
        self.pm_label = QLabel("MEM:---")
        self.pm_label.setStyleSheet("color:#555; font-size:7pt; font-family:monospace;")
        layout.addWidget(self.pm_label)

        # Prediction accuracy
        self.pred_acc_label = QLabel("PRED:---")
        self.pred_acc_label.setStyleSheet("color:#555; font-size:7pt; font-family:monospace;")
        layout.addWidget(self.pred_acc_label)

        # Historical similarity
        self.sim_label = QLabel("SIM:---")
        self.sim_label.setStyleSheet("color:#555; font-size:7pt; font-family:monospace;")
        layout.addWidget(self.sim_label)

        # Sequence trail (event dots)
        self.seq_widget = QWidget()
        seq_layout = QHBoxLayout(self.seq_widget)
        seq_layout.setContentsMargins(0, 0, 0, 0)
        seq_layout.setSpacing(2)
        self._seq_dots: list[QLabel] = []
        for _ in range(12):
            dot = QLabel("·")
            dot.setStyleSheet("color:#333; font-size:9pt; font-weight:bold; font-family:monospace;")
            dot.setMaximumWidth(8)
            self._seq_dots.append(dot)
            seq_layout.addWidget(dot)
        seq_layout.addStretch()
        layout.addWidget(self.seq_widget, 1)

    def update_from_status(self, st: Any) -> None:
        """Update all widgets from EngineStatus."""
        # Adaptive confidence
        ac = getattr(st, "adaptive_confidence", 0)
        ac_color = "#5a9a6a" if ac >= 75 else "#8a8a4a" if ac >= 50 else "#555"
        self.conf_gauge.setText(f"A-CONF:{ac:.0f}")
        self.conf_gauge.setStyleSheet(f"color:{ac_color}; font-size:7pt; font-family:monospace;")

        # Quality
        qp = getattr(st, "quality_prediction", None)
        if qp and qp.breakout_quality_score > 0:
            q = qp.breakout_quality_score
            q_color = "#5a9a6a" if q >= 60 else "#8a8a4a" if q >= 35 else "#555"
            self.quality_label.setText(f"QUAL:{q:.0f}")
            self.quality_label.setStyleSheet(f"color:{q_color}; font-size:7pt; font-family:monospace;")
            self.quality_label.setToolTip(
                f"follow={qp.expected_followthrough:.2f} "
                f"cont={qp.continuation_probability:.2f} "
                f"retrace={qp.expected_retrace_depth:.2f}"
            )
        else:
            self.quality_label.setText("QUAL:---")

        # Fake breakout risk
        if qp:
            fr = qp.fake_breakout_risk
            fr_color = "#c85a5a" if fr >= 50 else "#8a7a5a" if fr >= 25 else "#555"
            self.fake_risk_label.setText(f"FAKE:{fr:.0f}%")
            self.fake_risk_label.setStyleSheet(f"color:{fr_color}; font-size:7pt; font-family:monospace;")
        else:
            self.fake_risk_label.setText("FAKE:---%")

        # Trap suppression
        sup = getattr(st, "suppression", None)
        if sup:
            tc = sup.trap_confidence
            tc_color = "#c85a5a" if tc >= 60 else "#8a7a4a" if tc >= 30 else "#555"
            self.trap_label.setText(f"TRAP:{tc:.0f}%")
            self.trap_label.setStyleSheet(f"color:{tc_color}; font-size:7pt; font-family:monospace;")
            self.trap_label.setToolTip(f"type={sup.dominant_trap_type} reason={sup.suppression_reason}")
        else:
            self.trap_label.setText("TRAP:---%")

        # Evolution trend
        evo = getattr(st, "evolution", None)
        if evo:
            trend = evo.trend
            trend_map = {
                "strengthening": ("STR", "#5a9a6a"),
                "weakening": ("WKN", "#c85a4a"),
                "exhaustion": ("EXH", "#c88a4a"),
                "hidden_continuation": ("HID", "#5a8ac8"),
                "neutral": ("NEU", "#555"),
            }
            display, evo_color = trend_map.get(trend, (trend[:3].upper(), "#555"))
            evo_extra = ""
            if evo.exhaustion_risk > 0.3:
                evo_extra = " !EXH"
            elif evo.hidden_continuation_score > 0.5:
                evo_extra = " !HID"
            self.evo_label.setText(f"EVO:{display}{evo_extra}")
            self.evo_label.setStyleSheet(f"color:{evo_color}; font-size:7pt; font-family:monospace;")
            self.evo_label.setToolTip(
                f"strength={evo.trend_strength:.2f} "
                f"decay={evo.pressure_decay_rate:.2f} "
                f"eff={evo.buildup_efficiency:.2f}"
            )
        else:
            self.evo_label.setText("EVO:---")

        # Live score
        ls = getattr(st, "live_evolution_score", 0)
        improving = getattr(st, "live_improving", False)
        ls_color = "#5a9a6a" if improving else "#555"
        arrow = "▲" if improving else ""
        self.live_score_label.setText(f"LIVE:{ls:.0f}{arrow}")
        self.live_score_label.setStyleSheet(f"color:{ls_color}; font-size:7pt; font-family:monospace;")

        # Pattern memory
        pmc = getattr(st, "pattern_memory_count", 0)
        top_arch = getattr(st, "top_archetype", "")
        pm_text = f"MEM:{pmc}"
        if top_arch:
            pm_text += f" {top_arch[:12]}"
        self.pm_label.setText(pm_text)
        self.pm_label.setStyleSheet("color:#5a8a7a; font-size:7pt; font-family:monospace;")

        # Prediction accuracy
        pa = getattr(st, "prediction_accuracy", 0)
        pa_color = "#5a9a6a" if pa > 0.6 else "#8a8a4a" if pa > 0.4 else "#555"
        self.pred_acc_label.setText(f"PRED:{pa:.0%}")
        self.pred_acc_label.setStyleSheet(f"color:{pa_color}; font-size:7pt; font-family:monospace;")

        # Similarity traits
        t1 = getattr(st, "trait_top1", "")
        t1s = getattr(st, "trait_top1_sim", 0)
        t2 = getattr(st, "trait_top2", "")
        t2s = getattr(st, "trait_top2_sim", 0)
        t3 = getattr(st, "trait_top3", "")
        t3s = getattr(st, "trait_top3_sim", 0)
        sim_parts = []
        if t1:
            sim_parts.append(f"{t1}:{t1s:.0%}")
        if t2:
            sim_parts.append(f"{t2}:{t2s:.0%}")
        if t3:
            sim_parts.append(f"{t3}:{t3s:.0%}")
        if sim_parts:
            sim_color = "#5a8a7a" if t1s > 0.7 else "#8a8a4a" if t1s > 0.5 else "#555"
            self.sim_label.setText("SIM:" + " ".join(sim_parts))
            self.sim_label.setStyleSheet(f"color:{sim_color}; font-size:7pt; font-family:monospace;")
        else:
            self.sim_label.setText("SIM:---")

        # Sequence trail (from pressure evolution state)
        if evo:
            self._update_sequence_trail(evo.trend)

    def _update_sequence_trail(self, trend: str) -> None:
        """Show a simple 12-dot trail representing the behavioral phase."""
        phase_colors = {
            "strengthening": "#5a9a6a",
            "weakening": "#c85a4a",
            "exhaustion": "#c88a4a",
            "hidden_continuation": "#5a8ac8",
            "neutral": "#333",
        }
        color = phase_colors.get(trend, "#333")
        for dot in self._seq_dots:
            dot.setText("●")
            dot.setStyleSheet(f"color:{color}; font-size:7pt; font-weight:bold; font-family:monospace;")


class RealtimeChart(QWidget):
    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._enabled = _HAS_PYQTGRAPH and pg is not None
        self.setMinimumHeight(60)
        self.setMaximumHeight(120)
        self._last_chart_render = 0.0
        self._chart_throttle = 0.5  # max 2 updates/sec
        if not self._enabled:
            layout = QVBoxLayout(self)
            lbl = QLabel("chart disabled (pyqtgraph/numpy not found)")
            lbl.setStyleSheet("color:#444; font-size:8pt;")
            lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
            layout.addWidget(lbl)
            self._price_curve = None
            self._timestamps = collections.deque(maxlen=600)
            self._prices = collections.deque(maxlen=600)
            self._start_time = 0.0
            return
        pg.setConfigOptions(antialias=False)
        self.plot = pg.PlotWidget(self, background="#101010")
        self.plot.setLabel("left", "", color="#444")
        self.plot.showGrid(x=True, y=True, alpha=0.08)
        self.plot.getAxis("bottom").setTickFont(QFont("monospace", 6))
        self.plot.getAxis("left").setTickFont(QFont("monospace", 6))
        self.plot.getAxis("bottom").setStyle(tickFont=QFont("monospace", 6))
        self.plot.getAxis("left").setStyle(tickFont=QFont("monospace", 6))
        self.plot.setMenuEnabled(False)

        self._price_curve = self.plot.plot(pen=pg.mkPen("#5a8a7a", width=1.5), name="price")
        self._high_line = self.plot.plot(
            pen=pg.mkPen("#7a6a4a", width=1, style=Qt.PenStyle.DashLine), name="5m high"
        )
        self._entry_scatter = pg.ScatterPlotItem(size=10, brush="#5a9a6a", symbol="t2")
        self._exit_scatter = pg.ScatterPlotItem(size=10, brush="#9a5a5a", symbol="x")
        self._breakout_scatter = pg.ScatterPlotItem(size=8, brush="#7aa8b8", symbol="o")
        self.plot.addItem(self._entry_scatter)
        self.plot.addItem(self._exit_scatter)
        self.plot.addItem(self._breakout_scatter)

        self._timestamps: collections.deque[float] = collections.deque(maxlen=600)
        self._prices: collections.deque[float] = collections.deque(maxlen=600)
        self._start_time: float = 0.0

    def update_price(self, price: float) -> None:
        if not self._enabled or price <= 0:
            return
        now = time.monotonic()
        if now - self._last_chart_render < self._chart_throttle:
            return
        self._last_chart_render = now
        if not self._start_time:
            self._start_time = now
        self._timestamps.append(now)
        self._prices.append(price)
        elapsed = [t - self._start_time for t in self._timestamps]
        if len(elapsed) > 1:
            self._price_curve.setData(np.array(elapsed), np.array(self._prices))
            high_val = max(self._prices)
            self._high_line.setData(np.array([elapsed[0], elapsed[-1]]), np.array([high_val, high_val]))

    def add_marker(self, marker_type: str, price: float) -> None:
        if not self._enabled or not self._timestamps or not self._start_time or price <= 0:
            return
        t = self._timestamps[-1] - self._start_time
        item = {
            "entry": self._entry_scatter,
            "exit": self._exit_scatter,
            "breakout": self._breakout_scatter,
        }.get(marker_type)
        if item:
            item.addPoints([{"pos": (t, price)}])

    def reset(self) -> None:
        if not self._enabled:
            self._timestamps.clear()
            self._prices.clear()
            self._start_time = 0.0
            return
        self._timestamps.clear()
        self._prices.clear()
        self._start_time = 0.0
        self._price_curve.clear()
        self._high_line.clear()
        self._entry_scatter.clear()
        self._exit_scatter.clear()
        self._breakout_scatter.clear()


class MainWindow(QMainWindow):
    def __init__(
        self,
        logger: Logger,
        settings: Settings,
        loop: asyncio.AbstractEventLoop,
    ) -> None:
        super().__init__()
        self.logger = logger
        self.settings = settings
        self.loop = loop
        self.engine: BreakoutEngine | None = None
        self._client: BinanceClient | None = None

        self._status_bridge = _StatusBridge()
        self._status_bridge.status.connect(self._render_status)

        self.setWindowTitle("scalpbot — Binance Futures Breakout Scalper")
        self.resize(QSize(1360, 880))
        self.setStyleSheet(DARK_QSS)

        self._symbol_load_task: asyncio.Task | None = None
        self._marker_entry_placed = False
        self._marker_exit_placed = False
        self._build_ui()
        self._populate_from_settings()
        self._wire_logger()
        self._render_throttle = 0.166  # max 6 fps
        self._last_render_time = 0.0
        self._last_status: EngineStatus | None = None
        QApplication.instance().aboutToQuit.connect(self._on_quit)

    def start_late_init(self) -> None:
        self._schedule_symbol_load()

    # ====================================================================
    # UI
    # ====================================================================

    def _build_ui(self) -> None:
        central = QWidget()
        self.setCentralWidget(central)
        outer = QVBoxLayout(central)
        outer.setContentsMargins(6, 6, 6, 6)
        outer.setSpacing(4)

        outer.addWidget(self._build_top_bar())
        outer.addWidget(self._build_metrics_strip())
        outer.addWidget(self._build_micro_strip())
        outer.addWidget(self._build_score_bar())
        outer.addWidget(self._build_state_bar())
        outer.addWidget(self._build_filter_debug())

        self._chart_wrap = self._build_chart_panel()
        outer.addWidget(self._chart_wrap)

        # Behavioral analytics bar
        self._behavior_bar = BehavioralBar()
        outer.addWidget(self._behavior_bar)

        splitter = QSplitter(Qt.Orientation.Vertical)
        splitter.addWidget(self._build_settings_panel())
        splitter.addWidget(self._build_log_panel())
        splitter.setStretchFactor(0, 80)
        splitter.setStretchFactor(1, 20)
        outer.addWidget(splitter, 1)

    # ---- Top bar ----

    def _build_top_bar(self) -> QWidget:
        bar = QWidget()
        layout = QHBoxLayout(bar)
        layout.setContentsMargins(0, 0, 0, 2)
        layout.setSpacing(8)

        self.conn_label = QLabel("\u25cf DISCONNECTED")
        self.conn_label.setStyleSheet("color:#7a4a4a; font-weight:bold; font-size:9pt;")
        layout.addWidget(self.conn_label)

        self.ping_label = QLabel("---ms")
        self.ping_label.setStyleSheet("color:#555; font-size:8pt;")
        layout.addWidget(self.ping_label)

        layout.addWidget(_vsep())

        fbold = QFont()
        fbold.setBold(True)
        self.top_symbol = QLabel("---")
        self.top_symbol.setFont(fbold)
        self.top_symbol.setStyleSheet("color:#8ab0b8; font-size:12pt;")
        layout.addWidget(self.top_symbol)

        layout.addWidget(_vsep())

        self.balance_label = QLabel("Bal:---")
        self.balance_label.setStyleSheet("color:#777; font-size:8pt;")
        layout.addWidget(self.balance_label)

        self.trades_label = QLabel("T:0")
        self.trades_label.setStyleSheet("color:#777; font-size:8pt;")
        layout.addWidget(self.trades_label)

        self.wr_label = QLabel("WR:---")
        self.wr_label.setStyleSheet("color:#777; font-size:8pt;")
        layout.addWidget(self.wr_label)

        self.pnl_label = QLabel("PnL:+0.00")
        self.pnl_label.setStyleSheet("color:#6a8a6a; font-weight:bold; font-size:9pt;")
        layout.addWidget(self.pnl_label)

        self.pos_label = QLabel("Pos:---")
        self.pos_label.setStyleSheet("color:#777; font-size:8pt;")
        layout.addWidget(self.pos_label)

        self.pos_pnl_label = QLabel("")
        self.pos_pnl_label.setStyleSheet("color:#666; font-size:8pt;")
        layout.addWidget(self.pos_pnl_label)

        self.paper_badge = QLabel("PAPER")
        self.paper_badge.setStyleSheet(
            "background-color:#1e1e1e; color:#777; font-size:7pt; "
            "padding:0 5px; border-radius:2px; border:1px solid #333;"
        )
        layout.addWidget(self.paper_badge)

        layout.addStretch()

        self.chart_cb = QCheckBox("Chart")
        self.chart_cb.setChecked(True)
        self.chart_cb.toggled.connect(self._on_toggle_chart)
        layout.addWidget(self.chart_cb)

        self.start_btn = QPushButton("START")
        self.start_btn.setObjectName("start_btn")
        self.start_btn.setFixedWidth(72)
        self.start_btn.clicked.connect(self._on_start)
        layout.addWidget(self.start_btn)

        self.stop_btn = QPushButton("STOP")
        self.stop_btn.setObjectName("stop_btn")
        self.stop_btn.setFixedWidth(72)
        self.stop_btn.setEnabled(False)
        self.stop_btn.clicked.connect(self._on_stop)
        layout.addWidget(self.stop_btn)

        self.pause_btn = QPushButton("PAUSE")
        self.pause_btn.setObjectName("pause_btn")
        self.pause_btn.setFixedWidth(64)
        self.pause_btn.setEnabled(False)
        self.pause_btn.clicked.connect(self._on_pause)
        layout.addWidget(self.pause_btn)

        return bar

    # ---- Metrics strip ----

    def _build_metrics_strip(self) -> QWidget:
        strip = QWidget()
        strip.setStyleSheet("background-color:#121212; border:1px solid #222; border-radius:2px;")
        grid = QGridLayout(strip)
        grid.setContentsMargins(8, 3, 8, 3)
        grid.setHorizontalSpacing(14)
        grid.setVerticalSpacing(1)

        ms = [
            ("price", "Price", "---", "#8ab0b8"),
            ("spread", "Sprd", "---", "#b0b0b0"),
            ("delta", "\u0394 60s", "---", "#b0b0b0"),
            ("delta15", "\u0394 15s", "---", "#b0b0b0"),
            ("d_vel", "\u0394Vel", "---", "#b0b0b0"),
            ("imb5", "Imb5", "---", "#b0b0b0"),
            ("imb10", "Imb10", "---", "#b0b0b0"),
            ("wimb", "WImb", "---", "#b0b0b0"),
            ("buyr", "BuyR", "---", "#b0b0b0"),
            ("aggr", "Aggr%", "---", "#b0b0b0"),
        ]
        ms2 = [
            ("tps", "T/S", "---", "#b0b0b0"),
            ("vps", "V/S", "---", "#b0b0b0"),
            ("press", "Pressure", "---", "#b0b0b0"),
            ("ping", "Ping", "---", "#555"),
            ("depth_age", "Depth", "---", "#b0b0b0"),
        ]
        self._metric_labels: dict[str, MetricLabel] = {}
        ms3 = [
            ("accel", "Accel", "---", "#b0b0b0"),
            ("conf", "Conf%", "---", "#b0b0b0"),
            ("gates", "Gates", "---", "#b0b0b0"),
            ("vel1s", "Vel1s", "---", "#b0b0b0"),
            ("vel5s", "Vel5s", "---", "#b0b0b0"),
            ("absorb", "Absorb", "---", "#b0b0b0"),
        ]
        for i, (key, name, default, color) in enumerate(ms + ms2 + ms3):
            ml = MetricLabel(name, default, color)
            self._metric_labels[key] = ml
            if i < 10:
                row, col = 0, i
            elif i < 20:
                row, col = 1, i - 10
            else:
                row, col = 2, i - 20
            grid.addWidget(ml, row, col)

        self.bidask_label = QLabel("bid:--- / ask:---")
        self.bidask_label.setStyleSheet("color:#555; font-size:7pt;")
        grid.addWidget(self.bidask_label, 2, 0, 1, 2)
        self.why_label = QLabel("")
        self.why_label.setStyleSheet("color:#666; font-size:7pt; font-style:italic;")
        grid.addWidget(self.why_label, 2, 2, 1, 8)

        return strip

    # ---- Microstructure alerts ----

    def _build_micro_strip(self) -> QWidget:
        strip = QWidget()
        strip.setStyleSheet("background-color:#0f0f0f; border:1px solid #1c1c1c; border-radius:2px;")
        layout = QHBoxLayout(strip)
        layout.setContentsMargins(6, 1, 6, 1)
        layout.setSpacing(8)

        self.alert_score = QLabel("SCORE:--")
        self.alert_score.setStyleSheet("color:#888; font-size:8pt; font-weight:bold; font-family:monospace;")
        layout.addWidget(self.alert_score)
        layout.addWidget(_hsep())

        self.alert_sweep = QLabel("")
        self.alert_abs = QLabel("")
        self.alert_spoof = QLabel("")
        self.alert_burst = QLabel("")
        self.alert_grab = QLabel("")
        self.alert_exhaust = QLabel("")
        for w in (self.alert_sweep, self.alert_abs, self.alert_spoof, self.alert_burst, self.alert_grab, self.alert_exhaust):
            w.setStyleSheet("color:#333; font-size:7pt; font-family:monospace;")
            layout.addWidget(w)

        layout.addStretch()

        self.alert_regime = QLabel("")
        self.alert_regime.setStyleSheet("color:#555; font-size:7pt; font-family:monospace;")
        layout.addWidget(self.alert_regime)

        self.alert_depth_health = QLabel("")
        self.alert_depth_health.setStyleSheet("color:#333; font-size:7pt;")
        layout.addWidget(self.alert_depth_health)

        return strip

    # ---- Score breakdown bar ----

    def _build_score_bar(self) -> QWidget:
        bar = QWidget()
        bar.setStyleSheet("background-color:#0e0e0e; border:1px solid #1a1a1a; border-radius:2px;")
        layout = QHBoxLayout(bar)
        layout.setContentsMargins(6, 0, 6, 0)
        layout.setSpacing(4)

        self.score_long_bar = QProgressBar()
        self.score_long_bar.setRange(0, 100)
        self.score_long_bar.setValue(0)
        self.score_long_bar.setFixedHeight(10)
        self.score_long_bar.setTextVisible(False)
        self.score_long_bar.setStyleSheet(
            "QProgressBar {background:#1a1a1a; border:1px solid #2a3a2a; border-radius:2px;}"
            "QProgressBar::chunk {background:#3a6a4a; border-radius:1px;}"
        )
        layout.addWidget(QLabel("L:"))
        layout.addWidget(self.score_long_bar, 1)

        self.score_short_bar = QProgressBar()
        self.score_short_bar.setRange(0, 100)
        self.score_short_bar.setValue(0)
        self.score_short_bar.setFixedHeight(10)
        self.score_short_bar.setTextVisible(False)
        self.score_short_bar.setStyleSheet(
            "QProgressBar {background:#1a1a1a; border:1px solid #3a2a2a; border-radius:2px;}"
            "QProgressBar::chunk {background:#6a3a3a; border-radius:1px;}"
        )
        layout.addWidget(QLabel("S:"))
        layout.addWidget(self.score_short_bar, 1)

        self.score_thresh_label = QLabel("thresh:30")
        self.score_thresh_label.setStyleSheet("color:#555; font-size:7pt; font-family:monospace;")
        layout.addWidget(self.score_thresh_label)

        self.score_detail_label = QLabel("")
        self.score_detail_label.setStyleSheet("color:#666; font-size:7pt; font-family:monospace;")
        layout.addWidget(self.score_detail_label, 1)

        return bar

    # ---- State bar ----

    def _build_state_bar(self) -> QWidget:
        outer = QWidget()
        outer.setStyleSheet("background-color:#121212; border:1px solid #222; border-radius:2px;")
        layout = QHBoxLayout(outer)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        self.compact_state = CompactStateWidget()
        layout.addWidget(self.compact_state, 1)
        return outer

    # ---- Filter debug ----

    def _build_filter_debug(self) -> QWidget:
        outer = QWidget()
        outer.setStyleSheet("background-color:#101010; border:1px solid #1c1c1c; border-radius:2px;")
        layout = QHBoxLayout(outer)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        self.filter_debug = FilterDebugWidget()
        layout.addWidget(self.filter_debug, 1)
        return outer

    # ---- Chart panel ----

    def _build_chart_panel(self) -> QWidget:
        wrap = QWidget()
        wrap.setObjectName("chart_panel")
        wrap.setStyleSheet("background-color:#101010; border:1px solid #1c1c1c; border-radius:2px;")
        layout = QVBoxLayout(wrap)
        layout.setContentsMargins(2, 1, 2, 1)
        layout.setSpacing(0)
        self.chart = RealtimeChart()
        layout.addWidget(self.chart)
        return wrap

    def _on_toggle_chart(self, checked: bool) -> None:
        self._chart_wrap.setVisible(checked)

    # ---- Settings panel ----

    def _build_settings_panel(self) -> QWidget:
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setMinimumHeight(300)

        outer = QWidget()
        main_layout = QHBoxLayout(outer)
        main_layout.setContentsMargins(0, 0, 0, 0)
        main_layout.setSpacing(8)

        left = QWidget()
        left_form = QFormLayout(left)
        left_form.setLabelAlignment(Qt.AlignmentFlag.AlignLeft)
        left_form.setHorizontalSpacing(10)
        left_form.setVerticalSpacing(4)

        self.api_key_edit = QLineEdit()
        self.api_key_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self.api_key_edit.setPlaceholderText("API key")
        left_form.addRow("API Key:", self.api_key_edit)

        self.api_secret_edit = QLineEdit()
        self.api_secret_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self.api_secret_edit.setPlaceholderText("API secret")
        left_form.addRow("Secret:", self.api_secret_edit)

        left_form.addRow(_hsep())

        sym_row = QHBoxLayout()
        self.symbol_combo = QComboBox()
        self.symbol_combo.setEditable(True)
        self.symbol_combo.addItems(_FALLBACK_SYMBOLS)
        sym_row.addWidget(self.symbol_combo, 1)
        self.refresh_sym_btn = QPushButton("Reload")
        self.refresh_sym_btn.setFixedWidth(65)
        self.refresh_sym_btn.clicked.connect(self._schedule_symbol_load)
        sym_row.addWidget(self.refresh_sym_btn)
        left_form.addRow("Symbol:", sym_row)

        self.preset_combo = QComboBox()
        self.preset_combo.addItems(["(select)", "AGGRESSIVE", "BALANCED", "CONSERVATIVE"])
        self.preset_combo.currentTextChanged.connect(self._on_preset)
        left_form.addRow("Preset:", self.preset_combo)

        vol_lev = QHBoxLayout()
        self.volume_spin = QDoubleSpinBox()
        self.volume_spin.setRange(1, 100000); self.volume_spin.setDecimals(2)
        self.volume_spin.setSingleStep(10); self.volume_spin.setValue(30)
        self.volume_spin.setFixedWidth(100)
        vol_lev.addWidget(QLabel("Vol:"))
        vol_lev.addWidget(self.volume_spin)
        vol_lev.addSpacing(8)
        self.leverage_spin = QSpinBox()
        self.leverage_spin.setRange(1, 125); self.leverage_spin.setValue(20)
        self.leverage_spin.setFixedWidth(70)
        vol_lev.addWidget(QLabel("Lev:"))
        vol_lev.addWidget(self.leverage_spin)
        vol_lev.addStretch()
        left_form.addRow("Sizing:", vol_lev)

        left_form.addRow(_hsep())

        # Breakout group
        bg = QGroupBox("Breakout Detection")
        bf = QFormLayout(bg)
        bf.setVerticalSpacing(3)
        self.proximity_spin = _make_spin(0.01, 10, 2, 0.1, 1.0, 80)
        self.proximity_spin.setToolTip("Max distance from current 5m high (%). Closer = earlier entry, more false signals.")
        bf.addRow("Proximity %:", self.proximity_spin)
        self.confirmation_spin = _make_spin(0.001, 5, 3, 0.01, 0.01, 80)
        self.confirmation_spin.setToolTip("How far price must break above 5m high (%). Tighter = faster entry, more noise.")
        bf.addRow("Confirm %:", self.confirmation_spin)
        self.multi_tick_spin = QSpinBox()
        self.multi_tick_spin.setRange(0, 5000); self.multi_tick_spin.setSingleStep(50)
        self.multi_tick_spin.setValue(0); self.multi_tick_spin.setSuffix(" ms")
        self.multi_tick_spin.setFixedWidth(90)
        self.multi_tick_spin.setToolTip("Require price to hold above 5m high for N ms. Filters out wicks. 0=disabled.")
        bf.addRow("Multi-tick hold:", self.multi_tick_spin)
        self.velocity_spin = _make_spin(0, 10, 2, 0.01, 0, 80)
        self.velocity_spin.setToolTip("Min upward speed (bps/s). Filters out slow grinds. 0=disabled.")
        bf.addRow("Velocity bps:", self.velocity_spin)
        cluster_row = QHBoxLayout()
        self.cluster_window_spin = QSpinBox()
        self.cluster_window_spin.setRange(0, 10000); self.cluster_window_spin.setSingleStep(100)
        self.cluster_window_spin.setValue(1000); self.cluster_window_spin.setSuffix(" ms")
        self.cluster_window_spin.setFixedWidth(90)
        self.cluster_window_spin.setToolTip("Time window (ms) for trade clustering burst detection. 0=disabled.")
        cluster_row.addWidget(QLabel("Window:"))
        cluster_row.addWidget(self.cluster_window_spin)
        cluster_row.addSpacing(8)
        self.cluster_burst_spin = QSpinBox()
        self.cluster_burst_spin.setRange(0, 1000); self.cluster_burst_spin.setValue(5)
        self.cluster_burst_spin.setFixedWidth(60)
        self.cluster_burst_spin.setToolTip("Min trades in cluster window to confirm burst. 0=disabled.")
        cluster_row.addWidget(QLabel("Burst:"))
        cluster_row.addWidget(self.cluster_burst_spin)
        cluster_row.addStretch()
        bf.addRow("Cluster:", cluster_row)
        left_form.addRow(bg)

        # Tape group
        tg = QGroupBox("Tape Acceleration")
        tf = QFormLayout(tg)
        tf.setVerticalSpacing(3)
        self.tps_mult_spin = _make_spin(1, 100, 1, 0.5, 1.2, 70)
        self.tps_mult_spin.setToolTip("Min TPS multiplier vs 60s baseline. Higher = requires more trade frequency burst.")
        tf.addRow("TPS mult:", self.tps_mult_spin)
        self.vps_mult_spin = _make_spin(1, 100, 1, 0.5, 1.2, 70)
        self.vps_mult_spin.setToolTip("Min volume/sec multiplier vs 60s baseline. Higher = requires more volume burst.")
        tf.addRow("VPS mult:", self.vps_mult_spin)
        self.buy_delta_spin = _make_spin(-1e6, 1e6, 1, 10, 0, 100)
        self.buy_delta_spin.setToolTip("Min aggressive buy volume minus sell volume. Positive = buy pressure. 0=disabled.")
        tf.addRow("Buy delta:", self.buy_delta_spin)
        left_form.addRow(tg)

        # Orderbook group
        og = QGroupBox("Orderbook")
        of2 = QFormLayout(og)
        of2.setVerticalSpacing(3)
        self.imbalance_spin = _make_spin(-1, 1, 2, 0.05, 0.1, 70)
        self.imbalance_spin.setToolTip("Min bid/ask volume imbalance. +1 = all bids. Higher = stronger buy-wall conviction.")
        of2.addRow("Imbalance:", self.imbalance_spin)
        self.spread_comp_spin = _make_spin(0, 100, 1, 1, 0, 70)
        self.spread_comp_spin.setToolTip("Spread compression vs 60s avg (%). Compression signals rising urgency.")
        of2.addRow("Spread comp%:", self.spread_comp_spin)
        left_form.addRow(og)

        # Right column
        right = QWidget()
        right_form = QFormLayout(right)
        right_form.setLabelAlignment(Qt.AlignmentFlag.AlignLeft)
        right_form.setHorizontalSpacing(10)
        right_form.setVerticalSpacing(4)

        # Exit group
        eg = QGroupBox("Exit Strategy")
        ef = QFormLayout(eg)
        ef.setVerticalSpacing(3)
        self.trailing_ticks_spin = QSpinBox()
        self.trailing_ticks_spin.setRange(1, 1000); self.trailing_ticks_spin.setValue(2)
        self.trailing_ticks_spin.setFixedWidth(60)
        self.trailing_ticks_spin.setToolTip("Retrace from peak (in ticks) that triggers trailing stop exit.")
        ef.addRow("Trail ticks:", self.trailing_ticks_spin)
        self.sl_ticks_spin = QSpinBox()
        self.sl_ticks_spin.setRange(1, 1000); self.sl_ticks_spin.setValue(3)
        self.sl_ticks_spin.setFixedWidth(60)
        self.sl_ticks_spin.setToolTip("Max adverse move (in ticks) before hard stop-loss.")
        ef.addRow("SL ticks:", self.sl_ticks_spin)
        self.fake_breakout_spin = QSpinBox()
        self.fake_breakout_spin.setRange(0, 100); self.fake_breakout_spin.setValue(1)
        self.fake_breakout_spin.setFixedWidth(60)
        self.fake_breakout_spin.setToolTip("Ticks below entry that trigger instant fake-breakout exit. 0=disabled.")
        ef.addRow("Fake brk tics:", self.fake_breakout_spin)
        self.breakeven_cb = QCheckBox("Enabled")
        self.breakeven_cb.setChecked(True)
        ef.addRow("Breakeven:", self.breakeven_cb)
        self.breakeven_ticks_spin = QSpinBox()
        self.breakeven_ticks_spin.setRange(1, 1000); self.breakeven_ticks_spin.setValue(10)
        self.breakeven_ticks_spin.setFixedWidth(60)
        self.breakeven_ticks_spin.setToolTip("Ticks above entry that move SL to breakeven.")
        ef.addRow("BE trigger:", self.breakeven_ticks_spin)
        right_form.addRow(eg)

        # Order group
        otg = QGroupBox("Order Config")
        otf = QFormLayout(otg)
        otf.setVerticalSpacing(3)
        self.open_ot_combo = QComboBox()
        self.open_ot_combo.addItems(["IOC-LIMIT", "MARKET", "LIMIT", "POST-ONLY", "FOK"])
        self.open_ot_combo.setCurrentText("IOC-LIMIT")
        self.open_ot_combo.setFixedWidth(110)
        self.open_ot_combo.setToolTip("Order type for entry. IOC-LIMIT: aggressive but price-capped.")
        otf.addRow("Open type:", self.open_ot_combo)
        self.close_ot_combo = QComboBox()
        self.close_ot_combo.addItems(["MARKET", "IOC-LIMIT", "LIMIT"])
        self.close_ot_combo.setCurrentText("MARKET")
        self.close_ot_combo.setFixedWidth(110)
        self.close_ot_combo.setToolTip("Order type for exit. MARKET: fastest fill.")
        otf.addRow("Close type:", self.close_ot_combo)
        slip_row = QHBoxLayout()
        self.slippage_ticks_spin = QSpinBox()
        self.slippage_ticks_spin.setRange(0, 1000); self.slippage_ticks_spin.setValue(2)
        self.slippage_ticks_spin.setFixedWidth(50)
        self.slippage_ticks_spin.setToolTip("Max slippage ticks in paper mode.")
        slip_row.addWidget(QLabel("Slip:"))
        slip_row.addWidget(self.slippage_ticks_spin)
        slip_row.addSpacing(8)
        self.cancel_ms_spin = QSpinBox()
        self.cancel_ms_spin.setRange(50, 60000); self.cancel_ms_spin.setSingleStep(50)
        self.cancel_ms_spin.setValue(500); self.cancel_ms_spin.setFixedWidth(70)
        self.cancel_ms_spin.setSuffix(" ms")
        self.cancel_ms_spin.setToolTip("Time before IOC-LIMIT order auto-cancels.")
        slip_row.addWidget(QLabel("Cancel:"))
        slip_row.addWidget(self.cancel_ms_spin)
        slip_row.addStretch()
        otf.addRow(slip_row)
        right_form.addRow(otg)

        # Risk group
        rkg = QGroupBox("Risk Controls")
        rkf = QFormLayout(rkg)
        rkf.setVerticalSpacing(3)
        self.cooldown_spin = _make_spin(0, 300, 1, 0.5, 1, 60)
        self.cooldown_spin.setToolTip("Wait time (seconds) after exit before next entry.")
        rkf.addRow("Cooldown s:", self.cooldown_spin)
        self.max_loss_spin = _make_spin(0, 100000, 2, 5, 0, 80)
        self.max_loss_spin.setToolTip("Max cumulative loss (USDT) before bot stops. 0=unlimited.")
        rkf.addRow("Max loss $:", self.max_loss_spin)
        self.max_trades_spin = QSpinBox()
        self.max_trades_spin.setRange(0, 100000); self.max_trades_spin.setValue(0)
        self.max_trades_spin.setFixedWidth(60)
        self.max_trades_spin.setToolTip("Max trades per session. 0=unlimited.")
        rkf.addRow("Max trades:", self.max_trades_spin)
        right_form.addRow(rkg)

        # Mode group
        mdg = QGroupBox("Mode")
        mdf = QFormLayout(mdg)
        mdf.setVerticalSpacing(3)
        self.paper_cb = QCheckBox("Paper Mode"); self.paper_cb.setChecked(True)
        self.paper_cb.setToolTip("Simulate fills locally. No real orders sent.")
        mdf.addRow(self.paper_cb)
        self.testnet_cb = QCheckBox("Testnet"); self.testnet_cb.setChecked(False)
        self.testnet_cb.setToolTip("Use Binance testnet (requires testnet API keys).")
        mdf.addRow(self.testnet_cb)
        self.debug_cb = QCheckBox("Debug Mode"); self.debug_cb.setChecked(False)
        self.debug_cb.setToolTip("Log every filter value on each evaluation cycle.")
        mdf.addRow(self.debug_cb)
        self.sound_cb = QCheckBox("Sound Alerts"); self.sound_cb.setChecked(False)
        self.sound_cb.setToolTip("Beep on breakout/entry/exit/SL events.")
        mdf.addRow(self.sound_cb)
        self.ws_host_combo = QComboBox()
        self.ws_host_combo.addItems(["fstream.binance.com", "fstream.binance.me"])
        self.ws_host_combo.setToolTip("WebSocket host for Binance Futures data. Use .me if .com is restricted.")
        mdf.addRow("WS Host:", self.ws_host_combo)
        right_form.addRow(mdg)

        # Paper sim group
        pg2 = QGroupBox("Paper Simulation")
        pf = QFormLayout(pg2)
        pf.setVerticalSpacing(3)
        self.entry_latency_spin = QSpinBox()
        self.entry_latency_spin.setRange(0, 5000); self.entry_latency_spin.setSingleStep(10)
        self.entry_latency_spin.setValue(50); self.entry_latency_spin.setSuffix(" ms")
        self.entry_latency_spin.setFixedWidth(90)
        self.entry_latency_spin.setToolTip("Simulated network latency for entry orders.")
        pf.addRow("Entry latency:", self.entry_latency_spin)
        self.exit_latency_spin = QSpinBox()
        self.exit_latency_spin.setRange(0, 5000); self.exit_latency_spin.setSingleStep(10)
        self.exit_latency_spin.setValue(50); self.exit_latency_spin.setSuffix(" ms")
        self.exit_latency_spin.setFixedWidth(90)
        self.exit_latency_spin.setToolTip("Simulated network latency for exit orders.")
        pf.addRow("Exit latency:", self.exit_latency_spin)
        self.miss_fill_spin = _make_spin(0, 100, 1, 1, 0, 70)
        self.miss_fill_spin.setSuffix(" %")
        self.miss_fill_spin.setToolTip("Probability that an order fails to fill entirely.")
        pf.addRow("Miss fill %:", self.miss_fill_spin)
        self.liquidity_impact_spin = _make_spin(0, 1, 3, 0.01, 0, 70)
        self.liquidity_impact_spin.setToolTip("Simulated market impact per unit of quantity. 0=no impact.")
        pf.addRow("Liq impact:", self.liquidity_impact_spin)
        right_form.addRow(pg2)

        btn_row = QHBoxLayout()
        self.save_btn = QPushButton("Save"); self.save_btn.clicked.connect(self._on_save)
        btn_row.addWidget(self.save_btn)
        self.force_buy_btn = QPushButton("Force Buy")
        self.force_buy_btn.setObjectName("force_buy")
        self.force_buy_btn.setToolTip("Manually trigger a buy signal regardless of filters.")
        self.force_buy_btn.clicked.connect(self._on_force_buy)
        btn_row.addWidget(self.force_buy_btn)
        self.force_close_btn = QPushButton("Force Close")
        self.force_close_btn.setObjectName("force_close")
        self.force_close_btn.setToolTip("Manually close current position immediately.")
        self.force_close_btn.clicked.connect(self._on_force_close)
        btn_row.addWidget(self.force_close_btn)
        btn_row.addStretch()
        right_form.addRow(btn_row)

        main_layout.addWidget(left, 1)
        main_layout.addWidget(right, 1)

        scroll.setWidget(outer)
        return scroll

    # ---- Log panel ----

    def _build_log_panel(self) -> QWidget:
        self.log_edit = QPlainTextEdit()
        self.log_edit.setReadOnly(True)
        self.log_edit.setMaximumBlockCount(200)
        self.log_edit.setMinimumHeight(60)
        return self.log_edit

    # ====================================================================
    # WIRING
    # ====================================================================

    def _wire_logger(self) -> None:
        def on_log(line: str) -> None:
            self.log_edit.appendPlainText(line)
            sb = self.log_edit.verticalScrollBar()
            sb.setValue(sb.maximum())
        self.logger.subscribe(on_log)

    # ====================================================================
    # SETTINGS I/O
    # ====================================================================

    def _populate_from_settings(self) -> None:
        s = self.settings
        self.api_key_edit.setText(s.api_key)
        self.api_secret_edit.setText(s.api_secret)
        idx = self.symbol_combo.findText(s.symbol)
        self.symbol_combo.setCurrentIndex(idx) if idx >= 0 else self.symbol_combo.setCurrentText(s.symbol)
        self.volume_spin.setValue(s.volume_usdt)
        self.leverage_spin.setValue(s.leverage)
        self.proximity_spin.setValue(s.proximity_to_high_pct)
        self.confirmation_spin.setValue(s.breakout_confirmation_pct)
        self.multi_tick_spin.setValue(s.multi_tick_confirm_ms)
        self.velocity_spin.setValue(s.velocity_threshold_pct)
        self.cluster_window_spin.setValue(s.cluster_window_ms)
        self.cluster_burst_spin.setValue(s.cluster_burst_count)
        self.tps_mult_spin.setValue(s.trades_per_second_multiplier)
        self.vps_mult_spin.setValue(s.volume_per_second_multiplier)
        self.buy_delta_spin.setValue(s.aggressive_buy_delta_threshold)
        self.imbalance_spin.setValue(s.orderbook_imbalance_threshold)
        self.spread_comp_spin.setValue(s.spread_compression_threshold)
        self.trailing_ticks_spin.setValue(s.trailing_retrace_ticks)
        self.sl_ticks_spin.setValue(s.stop_loss_ticks)
        self.fake_breakout_spin.setValue(s.fake_breakout_reject_ticks)
        self.breakeven_cb.setChecked(s.break_even_enabled)
        self.breakeven_ticks_spin.setValue(s.break_even_trigger_ticks)
        self.open_ot_combo.setCurrentText(s.open_order_type)
        self.close_ot_combo.setCurrentText(s.close_order_type)
        self.slippage_ticks_spin.setValue(s.slippage_ticks)
        self.cancel_ms_spin.setValue(s.cancel_timeout_ms)
        self.cooldown_spin.setValue(s.cooldown_sec)
        self.max_loss_spin.setValue(s.max_loss_usdt)
        self.max_trades_spin.setValue(s.max_trades)
        self.paper_cb.setChecked(s.paper_mode)
        self.testnet_cb.setChecked(s.use_testnet)
        self.debug_cb.setChecked(s.debug_mode)
        self.sound_cb.setChecked(s.sound_enabled)
        idx = self.ws_host_combo.findText(s.futures_ws_url)
        if idx >= 0:
            self.ws_host_combo.setCurrentIndex(idx)
        else:
            self.ws_host_combo.setCurrentText(s.futures_ws_url)
        self.entry_latency_spin.setValue(s.entry_latency_ms)
        self.exit_latency_spin.setValue(s.exit_latency_ms)
        self.miss_fill_spin.setValue(s.miss_fill_pct)
        self.liquidity_impact_spin.setValue(s.liquidity_impact)

    def _gather_settings(self) -> Settings:
        s = Settings()
        s.api_key = self.api_key_edit.text().strip()
        s.api_secret = self.api_secret_edit.text().strip()
        s.symbol = self.symbol_combo.currentText().strip().upper()
        s.volume_usdt = self.volume_spin.value()
        s.leverage = self.leverage_spin.value()
        s.proximity_to_high_pct = self.proximity_spin.value()
        s.breakout_confirmation_pct = self.confirmation_spin.value()
        s.multi_tick_confirm_ms = self.multi_tick_spin.value()
        s.velocity_threshold_pct = self.velocity_spin.value()
        s.cluster_window_ms = self.cluster_window_spin.value()
        s.cluster_burst_count = self.cluster_burst_spin.value()
        s.trades_per_second_multiplier = self.tps_mult_spin.value()
        s.volume_per_second_multiplier = self.vps_mult_spin.value()
        s.aggressive_buy_delta_threshold = self.buy_delta_spin.value()
        s.orderbook_imbalance_threshold = self.imbalance_spin.value()
        s.spread_compression_threshold = self.spread_comp_spin.value()
        s.trailing_retrace_ticks = self.trailing_ticks_spin.value()
        s.stop_loss_ticks = self.sl_ticks_spin.value()
        s.fake_breakout_reject_ticks = self.fake_breakout_spin.value()
        s.break_even_enabled = self.breakeven_cb.isChecked()
        s.break_even_trigger_ticks = self.breakeven_ticks_spin.value()
        s.open_order_type = self.open_ot_combo.currentText()
        s.close_order_type = self.close_ot_combo.currentText()
        s.slippage_ticks = self.slippage_ticks_spin.value()
        s.cancel_timeout_ms = self.cancel_ms_spin.value()
        s.cooldown_sec = self.cooldown_spin.value()
        s.max_loss_usdt = self.max_loss_spin.value()
        s.max_trades = self.max_trades_spin.value()
        s.paper_mode = self.paper_cb.isChecked()
        s.use_testnet = self.testnet_cb.isChecked()
        s.debug_mode = self.debug_cb.isChecked()
        s.sound_enabled = self.sound_cb.isChecked()
        s.futures_ws_url = self.ws_host_combo.currentText().strip()
        s.entry_latency_ms = self.entry_latency_spin.value()
        s.exit_latency_ms = self.exit_latency_spin.value()
        s.miss_fill_pct = self.miss_fill_spin.value()
        s.liquidity_impact = self.liquidity_impact_spin.value()
        return s

    def _on_save(self) -> None:
        self._gather_settings().save()
        self.logger.log("settings saved")

    def _on_preset(self, name: str) -> None:
        if name == "(select)":
            return
        s = self.settings
        s.apply_preset(name)
        self._populate_from_settings()
        self.logger.log(f"preset {name} applied")

    # ====================================================================
    # SYMBOL LOADING
    # ====================================================================

    def _schedule_symbol_load(self) -> None:
        if self._symbol_load_task and not self._symbol_load_task.done():
            self._symbol_load_task.cancel()
        self._symbol_load_task = self.loop.create_task(self._load_symbols())

    def _cancel_symbol_load(self) -> None:
        if self._symbol_load_task and not self._symbol_load_task.done():
            self._symbol_load_task.cancel()

    async def _load_symbols(self) -> None:
        self.logger.log("loading Binance symbols...")
        syms = await fetch_binance_symbols()
        current = self.symbol_combo.currentText()
        self.symbol_combo.clear()
        self.symbol_combo.addItems(syms)
        idx = self.symbol_combo.findText(current)
        self.symbol_combo.setCurrentIndex(idx) if idx >= 0 else self.symbol_combo.setCurrentText(current)
        self.logger.log(f"loaded {len(syms)} USDT perpetual symbols")

    # ====================================================================
    # ENGINE LIFECYCLE
    # ====================================================================

    def _on_start(self) -> None:
        if self.engine is not None:
            self.logger.log("engine already running")
            return
        s = self._gather_settings()
        self.settings = s
        has_creds = bool(s.api_key and s.api_secret)
        if has_creds and not s.paper_mode:
            self._client = BinanceClient(api_key=s.api_key, api_secret=s.api_secret,
                                          testnet=s.use_testnet, proxy_url=s.proxy_url)
            self.logger.log("Binance live client created")
        else:
            self._client = None
            if not has_creds:
                self.logger.log("no API keys — paper mode only")
        self.chart.reset()
        self._marker_entry_placed = False
        self._marker_exit_placed = False
        self.engine = BreakoutEngine(settings=s, logger=self.logger, client=self._client)
        self.engine.set_status_callback(lambda st: self._status_bridge.status.emit(st))
        if s.sound_enabled:
            self.engine.set_sound_callback(self._on_sound)
        task = asyncio.create_task(self.engine.start(), name="engine_start")
        task.add_done_callback(lambda t: self._on_engine_started(t))
        self.start_btn.setEnabled(False)
        self.stop_btn.setEnabled(True)
        self.pause_btn.setEnabled(True)
        self.top_symbol.setText(s.symbol)
        self.paper_badge.setVisible(s.paper_mode)

    def _on_engine_started(self, task: asyncio.Task) -> None:
        try:
            task.result()
        except Exception as e:
            self.logger.log(f"engine start failed: {e!r}")
            self.start_btn.setEnabled(True)
            self.stop_btn.setEnabled(False)
            self.pause_btn.setEnabled(False)
            self.engine = None

    def _on_stop(self) -> None:
        if self.engine is None:
            return
        task = asyncio.create_task(self.engine.stop(), name="engine_stop")
        task.add_done_callback(lambda t: self._on_engine_stopped(t))
        self.stop_btn.setEnabled(False)
        self.pause_btn.setEnabled(False)

    def _on_engine_stopped(self, task: asyncio.Task) -> None:
        try:
            task.result()
        except Exception as e:
            self.logger.log(f"engine stop error: {e!r}")
        self.engine = None
        self.start_btn.setEnabled(True)
        self.conn_label.setText("\u25cf DISCONNECTED")
        self.conn_label.setStyleSheet("color:#7a4a4a; font-weight:bold; font-size:9pt;")

    def _on_sound(self, event: str) -> None:
        QApplication.instance().beep()

    # ====================================================================
    # STATUS RENDER
    # ====================================================================

    def _render_status(self, st: EngineStatus) -> None:
        now = time.monotonic()
        if now - self._last_render_time < self._render_throttle:
            return
        last = self._last_status
        if last is not None:
            # Skip if nothing meaningful changed
            if (st.state == last.state and st.mid == last.mid and st.score_total == last.score_total
                and st.connected == last.connected and st.regime == last.regime
                and st.position_side == last.position_side and st.confidence_pct == last.confidence_pct
                and st.gates_passed == last.gates_passed and st.cooldown_left == last.cooldown_left
                and st.trades_count == last.trades_count and st.realized_pnl == last.realized_pnl):
                return
        self._last_render_time = now
        self._last_status = st
        try:
            self._render_status_impl(st)
        except Exception as e:
            self.logger.log(f"[GUI] render error: {e!r}")

    def _render_status_impl(self, st: EngineStatus) -> None:
        if st.mid > 0:
            self.chart.update_price(st.mid)

        if st.state == "in_position" and not self._marker_entry_placed:
            self.chart.add_marker("entry", st.position_entry or st.mid)
            self._marker_entry_placed = True
            self._marker_exit_placed = False
        elif st.state != "in_position" and self._marker_entry_placed and not self._marker_exit_placed and not st.position_side:
            self.chart.add_marker("exit", st.mid)
            self._marker_exit_placed = True

        # ---- Top bar ----
        if st.connected and st.fresh:
            self.conn_label.setText("\u25cf CONNECTED")
            self.conn_label.setStyleSheet("color:#5a8a6a; font-weight:bold; font-size:9pt;")
        elif st.connected:
            self.conn_label.setText("\u25cf STALE")
            self.conn_label.setStyleSheet("color:#8a7a4a; font-weight:bold; font-size:9pt;")
        else:
            self.conn_label.setText("\u25cf DISCONNECTED")
            self.conn_label.setStyleSheet("color:#7a4a4a; font-weight:bold; font-size:9pt;")

        ping_c = "#5a7a6a" if st.ping_ms and st.ping_ms < 50 else "#8a7a4a" if st.ping_ms and st.ping_ms < 200 else "#8a6a6a"
        self.ping_label.setText(f"{st.ping_ms:.0f}ms" if st.ping_ms and st.ping_ms > 0 else "---ms")
        self.ping_label.setStyleSheet(f"color:{ping_c}; font-size:8pt;")
        self.top_symbol.setText(st.symbol)
        self.balance_label.setText(f"Bal:{st.balance_equity:.2f}" if st.balance_equity and st.balance_equity > 0 else "Bal:---")
        self.trades_label.setText(f"T:{st.trades_count}")
        has_wr = (st.winrate > 0 or st.trades_count > 0)
        wr_color = "#6a8a6a" if has_wr and st.winrate >= 50 else "#8a6a6a" if has_wr else "#555"
        self.wr_label.setText(f"WR:{st.winrate:.0f}%" if has_wr else "WR:---")
        self.wr_label.setStyleSheet(f"color:{wr_color}; font-size:8pt;")
        pnl_color = "#6a8a6a" if st.realized_pnl >= 0 else "#8a6a6a"
        self.pnl_label.setText(f"PnL:{st.realized_pnl:+.2f}")
        self.pnl_label.setStyleSheet(f"color:{pnl_color}; font-weight:bold; font-size:9pt;")
        if st.position_side:
            self.pos_label.setText(f"Pos:{st.position_side}")
            self.pos_label.setStyleSheet("color:#6a8a6a; font-size:8pt;")
            self.pos_pnl_label.setText(f"@{st.position_entry:.4f} UPnL:{st.position_pnl:+.4f}")
        else:
            self.pos_label.setText("Pos:---")
            self.pos_label.setStyleSheet("color:#555; font-size:8pt;")
            self.pos_pnl_label.setText("")
        self.paper_badge.setText("PAPER" if st.paper_mode else "LIVE")

        # ---- Metrics strip ----
        self._set_metric("price", f"{st.mid:.6f}" if st.mid and st.mid > 0 else "---", "#8ab0b8")
        spread_c = "#6a8a6a" if st.orderbook.spread_bps and st.orderbook.spread_bps < 5 else "#b0b0b0"
        self._set_metric("spread", f"{st.orderbook.spread_bps:.2f}" if st.orderbook.spread_bps else "---", spread_c)
        delta_c = "#6a8a6a" if st.delta_60s > 0 else "#8a6a6a"
        self._set_metric("delta", f"{st.delta_60s:+.0f}" if st.delta_60s else "---", delta_c)
        d15_c = "#6a8a6a" if st.delta_15s > 0 else "#8a6a6a"
        self._set_metric("delta15", f"{st.delta_15s:+.0f}" if st.delta_15s else "---", d15_c)
        press_c = "#5a9a6a" if st.pressure_persistence >= 50 else "#7a8a6a" if st.pressure_persistence >= 25 else "#b0b0b0"
        self._set_metric("d_vel", f"P:{st.pressure_persistence:.0f}" if st.pressure_persistence else "---", press_c)
        imb5_c = "#6a8a6a" if st.orderbook.imbalance_5 and st.orderbook.imbalance_5 > 0.1 else "#8a6a6a" if st.orderbook.imbalance_5 and st.orderbook.imbalance_5 < -0.1 else "#b0b0b0"
        self._set_metric("imb5", f"{st.orderbook.imbalance_5:+.3f}" if st.orderbook.imbalance_5 else "---", imb5_c)
        imb10_c = "#6a8a6a" if st.imbalance_10 and st.imbalance_10 > 0.1 else "#8a6a6a" if st.imbalance_10 and st.imbalance_10 < -0.1 else "#b0b0b0"
        self._set_metric("imb10", f"{st.imbalance_10:+.3f}" if st.imbalance_10 else "---", imb10_c)
        wimb_c = "#6a8a6a" if st.weighted_imb and st.weighted_imb > 0.1 else "#8a6a6a" if st.weighted_imb and st.weighted_imb < -0.1 else "#b0b0b0"
        self._set_metric("wimb", f"{st.weighted_imb:+.3f}" if st.weighted_imb else "---", wimb_c)
        buyr_c = "#6a8a6a" if st.buy_ratio > 0.6 else "#8a6a6a" if st.buy_ratio < 0.4 else "#b0b0b0"
        self._set_metric("buyr", f"{st.buy_ratio:.2f}" if st.buy_ratio else "---", buyr_c)
        self._set_metric("aggr", f"{st.delta_ratio_15s*100:.0f}%" if st.delta_ratio_15s else "---")
        self._set_metric("tps", f"{st.tps:.1f}" if st.tps else "---")
        self._set_metric("vps", f"{st.vps:.1f}" if st.vps else "---")
        press = f"B{st.buy_pressure_15s:.1f}" if st.buy_pressure_15s else "---"
        self._set_metric("press", press)
        ping_ms = st.ping_ms or 0
        ping_c = "#5a7a6a" if ping_ms > 0 and ping_ms < 50 else "#8a7a4a" if ping_ms < 200 else "#8a6a6a"
        self._set_metric("ping", f"{ping_ms:.0f}ms" if ping_ms > 0 else "---", ping_c)
        self._set_metric("depth_age", f"{st.depth_latency_ms:.0f}ms" if st.depth_latency_ms else "---")

        # Confidence / velocity / pressure row
        state_color = {
            "ready": "#5a9a6a", "candidate": "#8ab8a0",
            "accelerating": "#8ab8d0", "compressing": "#a8a060",
            "accumulating": "#777", "observing": "#555",
        }.get(st.candidate_state, "#555")
        self._set_metric("accel", f"{st.accel_strength:.1f}" if st.accel_strength else "---",
                         "#6a8a6a" if st.accel_strength >= 1.0 else "#b0b0b0")
        self._set_metric("conf", f"{st.breakout_confidence:.0f}%" if st.breakout_confidence else "---",
                         "#5a9a6a" if st.breakout_confidence >= 60 else "#b0b0b0")
        press_c = "#5a9a6a" if st.pressure_persistence >= 50 else "#b0b0b0"
        self._set_metric("gates", f"P:{st.pressure_persistence:.0f}" if st.pressure_persistence else "---", press_c)
        vel_c = "#6a8a6a" if st.score_velocity > 0 else "#8a6a6a" if st.score_velocity < 0 else "#b0b0b0"
        self._set_metric("vel1s", f"{st.score_velocity:+.1f}" if st.score_velocity else "---", vel_c)
        grind_c = "#6a9a7a" if st.grind_consistency > 0.5 else "#b0b0b0"
        self._set_metric("vel5s", f"G:{st.grind_consistency:.2f}" if st.grind_consistency else "---", grind_c)
        abs_c = "#c0a050" if st.absorption_score > 0.4 else "#333"
        self._set_metric("absorb", f"A:{st.absorption_score:.2f}" if st.absorption_score else "---", abs_c)

        self.bidask_label.setText(f"bid:{st.bid:.6f} ask:{st.ask:.6f}" if st.bid and st.ask else "bid:--- ask:---")
        # Pressure summary in why_label
        if st.candidate_state:
            self.why_label.setText(
                f"{st.candidate_state} att:{st.attacks_on_high} rec:{st.reclaim_count} "
                f"reclaim:{st.reclaim_speed:.1f}/s uptick:{st.uptick_ratio:.2f}"
            )
        else:
            self.why_label.setText(st.why_no_entry if st.why_no_entry else "")

        # ---- Microstructure alerts ----
        score_parts = []
        if st.score_side == "long":
            score_parts.append(f"L:{st.score_long:.0f}")
        elif st.score_side == "short":
            score_parts.append(f"S:{st.score_short:.0f}")
        score_parts.append(f"T:{st.score_total:.0f}")
        score_color = "#5a8a6a" if st.score_passed else "#888"
        pressure_display = f"P:{st.pressure_persistence:.0f} C:{st.breakout_confidence:.0f}"
        # Add adaptive confidence if available
        ac = getattr(st, "adaptive_confidence", 0)
        if ac:
            pressure_display += f" AC:{ac:.0f}"
        qp = getattr(st, "quality_prediction", None)
        if qp and qp.breakout_quality_score:
            pressure_display += f" Q:{qp.breakout_quality_score:.0f}"
        pressure_color = "#5a9a6a" if st.candidate_state == "ready" else "#8ab8a0" if st.candidate_state == "candidate" else "#888"
        self.alert_score.setText(f"SCORE:{' '.join(score_parts)} {pressure_display}")
        self.alert_score.setStyleSheet(f"color:{score_color}; font-size:8pt; font-weight:bold; font-family:monospace;")

        def _alert(label: QLabel, text: str, color: str) -> None:
            if text:
                label.setText(text)
                label.setStyleSheet(f"color:{color}; font-size:7pt; font-weight:bold; font-family:monospace;")
            else:
                label.setText("")
                label.setStyleSheet("color:#333; font-size:7pt; font-family:monospace;")

        _alert(self.alert_sweep, "SWEEP" if st.sweep else "", "#c0a050")
        _alert(self.alert_abs, f"ABS:{st.absorption_score:.2f}" if st.absorption_score and st.absorption_score > 0.3 else "", "#a06050")
        _alert(self.alert_spoof, "SPOOF" if st.spoof else "", "#a06050")
        _alert(self.alert_burst, "BURST" if st.tape_burst or st.burst_detected else "", "#60a080")
        _alert(self.alert_grab, "GRAB" if st.grab else "", "#a08040")
        if st.bid_exhaust:
            _alert(self.alert_exhaust, "BID-EXH", "#705050")
        elif st.ask_exhaust:
            _alert(self.alert_exhaust, "ASK-EXH", "#705050")
        else:
            _alert(self.alert_exhaust, "", "#333")

        regime_color = {
            "trend": "#6a8a6a", "momentum_continuation": "#5a9a7a",
            "squeeze": "#8a9a5a", "chop": "#8a7a4a",
            "panic": "#9a5a4a", "exhaustion": "#8a6a5a",
            "breakout_prep": "#5a9a6a",
            "neutral": "#555",
        }.get(st.regime, "#555")
        self.alert_regime.setText(f"{st.regime.upper()} ({st.regime_desc})" if st.regime != "neutral" else "")
        self.alert_regime.setStyleSheet(f"color:{regime_color}; font-size:7pt; font-family:monospace; font-weight:bold;")

        dhl_c = "#5a8a6a" if st.depth_latency_ms and st.depth_latency_ms < 200 else "#8a7a4a" if st.depth_latency_ms and st.depth_latency_ms < 500 else "#8a6a6a"
        self.alert_depth_health.setText(f"dLat:{st.depth_latency_ms:.0f}ms bboAge:{st.bbo_age_ms:.0f}ms" if st.depth_latency_ms else "")
        self.alert_depth_health.setStyleSheet(f"color:{dhl_c}; font-size:7pt; font-family:monospace;")

        # ---- Score bars ----
        self.score_long_bar.setValue(min(int(st.score_long), 100))
        self.score_short_bar.setValue(min(int(st.score_short), 100))
        self.score_thresh_label.setText(f"thresh:{st.score_threshold:.0f}")
        state_prefix = f"[{st.candidate_state.upper()}] " if st.candidate_state else ""
        # Append quality prediction and evolution to score detail
        detail = st.score_details or ""
        qp = getattr(st, "quality_prediction", None)
        if qp and qp.breakout_quality_score:
            detail += f" | Q:{qp.breakout_quality_score:.0f} FK:{qp.fake_breakout_risk:.0f}%"
        evo = getattr(st, "evolution", None)
        if evo:
            detail += f" {evo.trend.upper()[:3]}:{evo.trend_strength:.1f}"
        sup = getattr(st, "suppression", None)
        if sup and sup.trap_confidence > 20:
            detail += f" TRAP:{sup.trap_confidence:.0f}%"
        self.score_detail_label.setText(f"{state_prefix}{detail}" if detail else state_prefix)

        # ---- State display ----
        cd_left = st.cooldown_left or 0
        timer_text = f"({cd_left:.1f}s)" if cd_left > 0 else ""
        self.compact_state.set_state(st.state, st.score_passed, timer_text)

        # ---- Behavioral bar ----
        self._behavior_bar.update_from_status(st)

    def _set_metric(self, key: str, value: str, color: str | None = None) -> None:
        ml = self._metric_labels.get(key)
        if ml:
            ml.set_value(value, color)

    # ====================================================================
    # FORCE ACTIONS
    # ====================================================================

    def _on_force_buy(self) -> None:
        if self.engine is None:
            return
        asyncio.create_task(self.engine.force_buy()).add_done_callback(
            lambda t: self._check_task(t, "force_buy"))

    def _on_force_close(self) -> None:
        if self.engine is None:
            return
        asyncio.create_task(self.engine.force_close()).add_done_callback(
            lambda t: self._check_task(t, "force_close"))

    def _on_pause(self) -> None:
        if self.engine is None:
            return
        if self.engine.state.value in ("idle",):
            asyncio.create_task(self.engine.resume()).add_done_callback(
                lambda t: self._check_task(t, "resume"))
            self.pause_btn.setText("PAUSE")
        else:
            asyncio.create_task(self.engine.pause()).add_done_callback(
                lambda t: self._check_task(t, "pause"))
            self.pause_btn.setText("RESUME")

    def _check_task(self, task: asyncio.Task, name: str) -> None:
        try:
            task.result()
        except Exception as e:
            self.logger.log(f"{name}: {e!r}")

    # ====================================================================
    # QUIT
    # ====================================================================

    def _on_quit(self) -> None:
        self._cancel_symbol_load()
        if self.engine is not None:
            try:
                loop = asyncio.get_event_loop()
                if loop.is_running():
                    loop.create_task(self.engine.stop())
            except Exception:
                pass


# ---- Helpers ----

def _make_spin(min_v: float, max_v: float, decimals: int, step: float, default: float, width: int) -> QDoubleSpinBox:
    s = QDoubleSpinBox()
    s.setRange(min_v, max_v)
    s.setDecimals(decimals)
    s.setSingleStep(step)
    s.setValue(default)
    s.setFixedWidth(width)
    return s


def _vsep() -> QFrame:
    f = QFrame()
    f.setFrameShape(QFrame.Shape.VLine)
    f.setStyleSheet("color:#222;")
    f.setFixedWidth(1)
    return f


def _hsep() -> QFrame:
    f = QFrame()
    f.setFrameShape(QFrame.Shape.HLine)
    f.setStyleSheet("color:#1c1c1c;")
    f.setFixedHeight(1)
    return f
