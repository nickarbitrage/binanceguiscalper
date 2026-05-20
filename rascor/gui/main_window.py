"""Qt main window — matches the rascor v1.0.10 layout from the reference screenshot."""
from __future__ import annotations

import asyncio

from PyQt6.QtCore import QObject, QSize, Qt, pyqtSignal
from PyQt6.QtGui import QFont, QTextCursor
from PyQt6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QFormLayout,
    QFrame,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from rascor.config import MAX_EXTRA_SYMBOLS, Settings, SymbolConfig
from rascor.exchange.mexc_client import MexcWebClient
from rascor.exchange.symbols import intersect_symbols
from rascor.license.client import LicenseState, heartbeat_loop
from rascor.strategy.engine import EngineStatus, StrategyEngine
from rascor.utils.logger import Logger


class _StatusBridge(QObject):
    """Cross-thread bridge: engine pushes EngineStatus, GUI receives it on Qt thread."""
    status = pyqtSignal(object)


class SymbolConfigDialog(QDialog):
    """Modal editor for the FULL set of per-symbol fields of one SymbolConfig.

    The extras-table on the main window only exposes the most frequently
    edited fields (Symbol / Leader / Volume / Lev / Entry% / SL).  Power
    users who want a different cooldown / max_loss / anti-spread / ARM
    factor for a particular coin can open this dialog and edit every
    per-symbol field independently of the primary symbol's settings.
    """

    _ORDER_TYPES: tuple[str, ...] = (
        "LIMIT-CANCEL", "IOC-LIMIT", "MARKET", "LIMIT", "POST-ONLY", "FOK",
    )
    _CLOSE_ORDER_TYPES: tuple[str, ...] = (
        "MARKET", "IOC-LIMIT", "LIMIT", "LIMIT-CANCEL",
    )
    _LEADERS: tuple[str, ...] = ("BYBIT", "BINANCE")
    _OPEN_TYPES: tuple[str, ...] = ("ISOLATED", "CROSS")

    def __init__(self, sc: SymbolConfig, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle(f"Подробные настройки: {sc.symbol or '(новая монета)'}")
        self.resize(QSize(620, 720))
        self._sc = sc

        outer = QVBoxLayout(self)
        outer.setContentsMargins(12, 12, 12, 12)
        outer.setSpacing(10)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        form_widget = QWidget()
        form = QFormLayout(form_widget)
        form.setLabelAlignment(Qt.AlignmentFlag.AlignLeft)
        form.setHorizontalSpacing(12)
        form.setVerticalSpacing(6)

        # --- pair ---
        self.enabled_cb = QCheckBox("Активна (торговать этой монетой)")
        self.enabled_cb.setChecked(sc.enabled)
        form.addRow(self.enabled_cb)

        self.symbol_edit = QLineEdit(sc.symbol)
        self.symbol_edit.setPlaceholderText("например DOGE_USDC")
        form.addRow("Symbol:", self.symbol_edit)

        self.leader_combo = QComboBox()
        self.leader_combo.addItems(self._LEADERS)
        self.leader_combo.setCurrentText(sc.leader_exchange or "BYBIT")
        form.addRow("Reference exchange:", self.leader_combo)

        # --- sizing ---
        self.vol_min = self._double(0.0, 1_000_000.0, sc.volume_min_usdt, 2, 1.0)
        self.vol_max = self._double(0.0, 1_000_000.0, sc.volume_max_usdt, 2, 1.0)
        vol_row = QWidget()
        vh = QHBoxLayout(vol_row)
        vh.setContentsMargins(0, 0, 0, 0)
        vh.addWidget(QLabel("min"))
        vh.addWidget(self.vol_min, 1)
        vh.addWidget(QLabel("max"))
        vh.addWidget(self.vol_max, 1)
        form.addRow("Volume USDT (range):", vol_row)

        self.leverage = self._int(1, 500, sc.leverage)
        form.addRow("Leverage:", self.leverage)

        # --- entry ---
        self.entry_ticks = self._int(0, 10_000, sc.entry_ticks)
        form.addRow("Entry ticks (0=off, use %):", self.entry_ticks)
        self.entry_pct = self._double(0.0, 50.0, sc.entry_pct, 4, 0.001)
        form.addRow("Entry % (если ticks=0):", self.entry_pct)
        self.max_gap_pct = self._double(0.0, 100.0, sc.max_gap_pct, 4, 0.01)
        form.addRow("Max gap % (0=off, anomaly filter):", self.max_gap_pct)

        # --- exits ---
        self.exit_revert = self._int(0, 10_000, sc.exit_revert_ticks)
        form.addRow("Exit revert ticks:", self.exit_revert)
        self.convergence_exit = self._int(0, 10_000, sc.convergence_exit_ticks)
        form.addRow("Convergence exit ticks (0=off):", self.convergence_exit)
        self.sl_ticks = self._int(0, 10_000, sc.sl_ticks)
        form.addRow("Stop-loss ticks:", self.sl_ticks)
        self.sl_pct = self._double(0.0, 100.0, sc.sl_pct, 3, 0.05)
        form.addRow("Stop-loss % of notional (0=off):", self.sl_pct)
        self.sl_usdt = self._double(0.0, 1_000_000.0, sc.sl_usdt, 2, 0.1)
        form.addRow("Stop-loss USDT (0=off):", self.sl_usdt)

        # --- pacing / limits ---
        self.cooldown = self._double(0.0, 3600.0, sc.cooldown_sec, 2, 0.1)
        form.addRow("Cooldown after trade (sec):", self.cooldown)
        self.max_loss = self._double(0.0, 1_000_000.0, sc.max_loss_usdt, 2, 1.0)
        form.addRow("Max session loss USDT (0=off):", self.max_loss)
        self.max_trades = self._int(0, 1_000_000, sc.max_trades)
        form.addRow("Max trades per session (0=off):", self.max_trades)

        # --- order types ---
        self.order_type_combo = QComboBox()
        self.order_type_combo.addItems(self._ORDER_TYPES)
        if sc.order_type in self._ORDER_TYPES:
            self.order_type_combo.setCurrentText(sc.order_type)
        form.addRow("Order type (entry):", self.order_type_combo)

        self.close_order_combo = QComboBox()
        self.close_order_combo.addItems(self._CLOSE_ORDER_TYPES)
        if sc.close_order_type in self._CLOSE_ORDER_TYPES:
            self.close_order_combo.setCurrentText(sc.close_order_type)
        form.addRow("Order type (close):", self.close_order_combo)

        self.open_type_combo = QComboBox()
        self.open_type_combo.addItems(self._OPEN_TYPES)
        if sc.open_type in self._OPEN_TYPES:
            self.open_type_combo.setCurrentText(sc.open_type)
        form.addRow("Margin mode:", self.open_type_combo)

        self.slippage = self._int(0, 10_000, sc.slippage_ticks)
        form.addRow("Slippage ticks (LIMIT/IOC cap):", self.slippage)

        # --- anti-spread / protected market ---
        self.max_signal_age = self._int(0, 1_000_000, sc.max_signal_age_ms)
        form.addRow("Max signal age ms (0=off):", self.max_signal_age)
        self.max_drift = self._int(0, 10_000, sc.max_mexc_drift_ticks)
        form.addRow("Max MEXC drift ticks:", self.max_drift)
        self.entry_edge = self._int(0, 10_000, sc.entry_edge_ticks)
        form.addRow("Entry edge ticks (LIMIT-CANCEL):", self.entry_edge)
        self.entry_cancel = self._int(0, 1_000_000, sc.entry_cancel_ms)
        form.addRow("Entry cancel ms (LIMIT-CANCEL):", self.entry_cancel)
        self.post_fill = self._int(0, 1_000_000, sc.post_fill_check_ms)
        form.addRow("Post-fill check ms (0=off):", self.post_fill)

        # --- arm-after-convergence ---
        self.arm_cb = QCheckBox("Ждать схождения перед SL/TP (рекомендуется)")
        self.arm_cb.setChecked(sc.arm_after_convergence)
        form.addRow(self.arm_cb)
        self.arm_factor = self._double(0.0, 1.0, sc.arm_gap_factor, 3, 0.05)
        form.addRow("Arm gap factor (0..1):", self.arm_factor)

        scroll.setWidget(form_widget)
        outer.addWidget(scroll, 1)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        outer.addWidget(buttons)

    def _int(self, lo: int, hi: int, value: int) -> QSpinBox:
        sb = QSpinBox()
        sb.setRange(lo, hi)
        sb.setValue(int(value))
        return sb

    def _double(self, lo: float, hi: float, value: float, decimals: int, step: float) -> QDoubleSpinBox:
        sb = QDoubleSpinBox()
        sb.setRange(lo, hi)
        sb.setDecimals(decimals)
        sb.setSingleStep(step)
        sb.setValue(float(value))
        return sb

    def result_config(self) -> SymbolConfig:
        """Build a fresh SymbolConfig from the dialog widgets.  Call after exec()
        returns Accepted."""
        sym = self.symbol_edit.text().strip().upper()
        return SymbolConfig(
            enabled=self.enabled_cb.isChecked(),
            symbol=sym,
            leader_exchange=self.leader_combo.currentText().upper(),
            volume_min_usdt=float(self.vol_min.value()),
            volume_max_usdt=float(self.vol_max.value()),
            leverage=int(self.leverage.value()),
            entry_ticks=int(self.entry_ticks.value()),
            entry_pct=float(self.entry_pct.value()),
            exit_revert_ticks=int(self.exit_revert.value()),
            convergence_exit_ticks=int(self.convergence_exit.value()),
            max_gap_pct=float(self.max_gap_pct.value()),
            sl_ticks=int(self.sl_ticks.value()),
            sl_pct=float(self.sl_pct.value()),
            sl_usdt=float(self.sl_usdt.value()),
            cooldown_sec=float(self.cooldown.value()),
            max_loss_usdt=float(self.max_loss.value()),
            max_trades=int(self.max_trades.value()),
            order_type=self.order_type_combo.currentText(),
            close_order_type=self.close_order_combo.currentText(),
            open_type=self.open_type_combo.currentText(),
            slippage_ticks=int(self.slippage.value()),
            max_signal_age_ms=int(self.max_signal_age.value()),
            max_mexc_drift_ticks=int(self.max_drift.value()),
            entry_edge_ticks=int(self.entry_edge.value()),
            entry_cancel_ms=int(self.entry_cancel.value()),
            post_fill_check_ms=int(self.post_fill.value()),
            arm_after_convergence=self.arm_cb.isChecked(),
            arm_gap_factor=float(self.arm_factor.value()),
        )


# ---- visual style: dark theme similar to the screenshot ------------------

DARK_QSS = """
QWidget { background-color: #1f1f1f; color: #d8d8d8; font-size: 11pt; }
QLineEdit, QSpinBox, QDoubleSpinBox, QComboBox, QPlainTextEdit {
    background-color: #2b2b2b;
    color: #ececec;
    border: 1px solid #3a3a3a;
    border-radius: 3px;
    padding: 4px 6px;
    selection-background-color: #3478f6;
}
QPlainTextEdit { font-family: "Cascadia Mono", "Consolas", "Menlo", monospace; font-size: 10pt; }
QComboBox::drop-down { border: 0px; }
QPushButton {
    background-color: #3478f6;
    color: white;
    border: none;
    padding: 6px 14px;
    border-radius: 4px;
}
QPushButton:hover { background-color: #4286ff; }
QPushButton:disabled { background-color: #555; }
QCheckBox { spacing: 6px; }
QToolTip {
    background-color: #2f2f2f;
    color: #ececec;
    border: 1px solid #555;
    padding: 6px;
    font-size: 10pt;
}
"""


# Small fallback list shown before the async MEXC ∩ Bybit fetch completes.
_FALLBACK_SYMBOLS: list[str] = [
    # ---- USDC perpetuals shown FIRST so they don't get buried ----
    "BTC_USDC", "ETH_USDC", "SOL_USDC", "XRP_USDC", "DOGE_USDC",
    "BNB_USDC", "ADA_USDC", "AVAX_USDC", "LINK_USDC", "LTC_USDC",
    "TRX_USDC", "TON_USDC", "DOT_USDC", "HBAR_USDC", "AAVE_USDC",
    "SUI_USDC", "TAO_USDC", "PEPE_USDC", "SHIB_USDC", "WIF_USDC",
    "FARTCOIN_USDC", "PENGU_USDC", "ZEC_USDC", "WLD_USDC", "XLM_USDC",
    "HYPE_USDC", "PUMPFUN_USDC", "WLFI_USDC", "XAUT_USDC", "APT_USDC",
    "ARB_USDC", "BCH_USDC", "AEVO_USDC", "1000BONK_USDC", "BIO_USDC",
    # Top-cap USDT majors
    "BTC_USDT", "ETH_USDT", "SOL_USDT", "BNB_USDT", "XRP_USDT",
    "DOGE_USDT", "TON_USDT", "AVAX_USDT", "ADA_USDT", "TRX_USDT",
    "LINK_USDT", "DOT_USDT", "MATIC_USDT", "POL_USDT", "LTC_USDT",
    "BCH_USDT", "ATOM_USDT", "NEAR_USDT", "APT_USDT", "FIL_USDT",
    "ETC_USDT", "ICP_USDT", "HBAR_USDT", "VET_USDT", "ALGO_USDT",
    "AAVE_USDT", "RNDR_USDT", "RENDER_USDT", "FTM_USDT", "STX_USDT",
    "GRT_USDT", "EGLD_USDT", "AXS_USDT", "FLOW_USDT", "SAND_USDT",
    "MANA_USDT", "EOS_USDT", "XTZ_USDT", "MKR_USDT", "QNT_USDT",
    # Memes / 1000x (MEXC contract names use 1000-prefix for low-tick)
    "1000PEPE_USDT", "1000SHIB_USDT", "1000FLOKI_USDT", "1000BONK_USDT",
    "1000SATS_USDT", "1000XEC_USDT", "1000RATS_USDT", "1000LUNC_USDT",
    "WIF_USDT", "BOME_USDT", "MEME_USDT", "BRETT_USDT", "POPCAT_USDT",
    "MEW_USDT", "MOG_USDT", "PNUT_USDT", "GOAT_USDT", "TURBO_USDT",
    "NEIRO_USDT", "ACT_USDT", "HMSTR_USDT", "CATI_USDT", "DOGS_USDT",
    "BANANA_USDT", "PONKE_USDT", "MICHI_USDT",
    # L2 / DeFi / new launches
    "SUI_USDT", "ARB_USDT", "OP_USDT", "INJ_USDT", "TIA_USDT",
    "JUP_USDT", "SEI_USDT", "PYTH_USDT", "STRK_USDT", "BLAST_USDT",
    "DYM_USDT", "ENA_USDT", "ETHFI_USDT", "PIXEL_USDT", "PORTAL_USDT",
    "MANTA_USDT", "ALT_USDT", "NOT_USDT", "ZK_USDT", "ZRO_USDT",
    "EIGEN_USDT", "REZ_USDT", "IO_USDT", "OMNI_USDT", "BB_USDT",
    "W_USDT", "TNSR_USDT", "SAGA_USDT", "MERL_USDT", "AEVO_USDT",
    "SCR_USDT", "BANANA_USDT", "TAO_USDT", "ONDO_USDT", "AI16Z_USDT",
    "ARKM_USDT", "MOVE_USDT", "ME_USDT", "USUAL_USDT", "VANA_USDT",
    "PENGU_USDT", "KMNO_USDT", "VIRTUAL_USDT", "S_USDT", "FARTCOIN_USDT",
    "TRUMP_USDT", "VINE_USDT", "BERA_USDT", "KAITO_USDT", "IP_USDT",
    "PI_USDT", "LAYER_USDT", "WAL_USDT", "SHELL_USDT", "GPS_USDT",
    "JTO_USDT", "DRIFT_USDT", "PRCL_USDT", "MOODENG_USDT", "PEOPLE_USDT",
    # Long-running mid-caps that are live on both MEXC + Bybit + Binance
    "UNI_USDT", "1INCH_USDT", "CRV_USDT", "COMP_USDT", "SNX_USDT",
    "YFI_USDT", "SUSHI_USDT", "BAT_USDT", "ZEC_USDT", "DASH_USDT",
    "ENS_USDT", "GMX_USDT", "JOE_USDT", "DYDX_USDT", "LDO_USDT",
    "RUNE_USDT", "KAS_USDT", "ORDI_USDT", "GALA_USDT", "CHZ_USDT",
    "ENJ_USDT", "BAND_USDT", "ANKR_USDT", "SXP_USDT", "ICX_USDT",
    "ZIL_USDT", "ONE_USDT", "QTUM_USDT", "WAVES_USDT", "OMG_USDT",
    "IOST_USDT", "STORJ_USDT", "CELR_USDT", "RVN_USDT", "ROSE_USDT",
    "MASK_USDT", "API3_USDT", "GMT_USDT", "JASMY_USDT", "AR_USDT",
    "BLUR_USDT", "MAGIC_USDT", "RDNT_USDT", "HOOK_USDT", "ID_USDT",
    "AGIX_USDT", "FET_USDT", "OCEAN_USDT", "WLD_USDT", "PENDLE_USDT",
    "SSV_USDT", "JOE_USDT", "RPL_USDT", "PEPE_USDT", "FLOKI_USDT",
    "MAV_USDT", "CYBER_USDT", "ARK_USDT", "WAXP_USDT", "BSV_USDT",
    "BAKE_USDT", "BICO_USDT", "CFX_USDT", "AGLD_USDT", "POWR_USDT",
    "COTI_USDT", "MTL_USDT", "REQ_USDT", "DENT_USDT", "ANT_USDT",
    "GLM_USDT", "ASTR_USDT", "POND_USDT", "HFT_USDT", "PHB_USDT",
    "BNX_USDT", "DAR_USDT", "TLM_USDT", "IDEX_USDT", "PERP_USDT",
    "LRC_USDT", "ZRX_USDT", "NMR_USDT", "GTC_USDT", "AUCTION_USDT",
    "CTSI_USDT", "BAL_USDT", "KAVA_USDT", "ROSE_USDT", "C98_USDT",
    "LPT_USDT", "ALPHA_USDT", "TRB_USDT", "CHR_USDT", "ANT_USDT",
    "XLM_USDT", "ALT_USDT", "RSR_USDT", "POLYX_USDT", "CKB_USDT",
    "FXS_USDT", "PHA_USDT", "REI_USDT", "RDNT_USDT", "CETUS_USDT",
    "AERO_USDT", "VELO_USDT", "ETHW_USDT", "NEIRO_USDT", "TRU_USDT",
    # ---- USDC perpetuals (MEXC ∩ {Bybit | Binance}) ----
    # Majors with USDC quote — supported on MEXC + Binance + Bybit (USDC-PERP).
    "BTC_USDC", "ETH_USDC", "SOL_USDC", "XRP_USDC", "DOGE_USDC",
    "BNB_USDC", "ADA_USDC", "AVAX_USDC", "LINK_USDC", "LTC_USDC",
    "TRX_USDC", "TON_USDC", "DOT_USDC", "HBAR_USDC", "AAVE_USDC",
    "SUI_USDC", "TAO_USDC", "PEPE_USDC", "SHIB_USDC", "WIF_USDC",
    "FARTCOIN_USDC", "PENGU_USDC", "ZEC_USDC", "WLD_USDC", "XLM_USDC",
    "HYPE_USDC", "PUMPFUN_USDC", "WLFI_USDC", "XAUT_USDC",
]
# Dedupe while preserving order.
_seen: set[str] = set()
_FALLBACK_SYMBOLS = [s for s in _FALLBACK_SYMBOLS if not (s in _seen or _seen.add(s))]
del _seen


# ---- detailed Russian tooltips for every control -------------------------

TOOLTIPS: dict[str, str] = {
    "uid": (
        "u_id-cookie веб-сессии mexc.com, начинается с «WEB...».\n"
        "Используется как авторизационный токен для приватных запросов\n"
        "к contract.mexc.com (открытие/закрытие позиций, плечо).\n\n"
        "МУЛЬТИАККАУНТ: можно вписать НЕСКОЛЬКО UID-ов — каждый с новой\n"
        "строки. Бот будет отправлять одну и ту же сделку параллельно\n"
        "на все аккаунты (каждый со своим случайным объёмом из диапазона\n"
        "Volume min/max).\n\n"
        "Получить: F12 → Application → Cookies → mexc.com → u_id.\n\n"
        "Хранится только в памяти процесса; на диск НЕ сохраняется.\n"
        "Если поле пустое — бот может работать только в Paper mode."
    ),
    "leader": (
        "Reference exchange — биржа-лидер, относительно которой смотрим разрыв.\n\n"
        "• BYBIT — Bybit V5 публичный WS orderbook.1.<symbol> (по умолчанию).\n"
        "• BINANCE — Binance USD-M Futures @bookTicker.\n\n"
        "Раскорреляция считается как: (leader_mid − mexc_mid) / mexc_mid · 100%.\n"
        "Бот предполагает, что MEXC «догонит» лидера, и открывает позицию\n"
        "на MEXC в направлении движения лидера."
    ),
    "symbol": (
        "Торговая пара (USDT-perp).\n\n"
        "Список заполняется пересечением фьючерсов MEXC ∩ Bybit:\n"
        "берутся только символы, которые торгуются на обеих биржах,\n"
        "чтобы можно было корректно сравнить top-of-book.\n\n"
        "Формат — как у MEXC: BTC_USDT, DOGE_USDT, и т.д."
    ),
    "volume": (
        "Объём ПОЗИЦИИ в USDT (или USDC для USDC-перпов) на одну сделку.\n\n"
        "Это уже НОМИНАЛ позиции — leverage НЕ умножается.\n"
        "Маржа, которую MEXC заблокирует = Volume / Leverage.\n\n"
        "min / max задают диапазон случайного разброса:\n"
        "• min == max → фиксированный объём.\n"
        "• min < max → каждая сделка получает случайное число из\n"
        "  uniform(min, max). Если включён мультиаккаунт — у каждого\n"
        "  аккаунта свой собственный random в этом диапазоне.\n\n"
        "Размер в контрактах = Volume / (mid_price × contract_size),\n"
        "округлённый вниз до vol_unit MEXC."
    ),
    "leverage": (
        "Плечо (1× — 500×, ограничено лимитом MEXC по символу).\n\n"
        "Перед открытием позиции бот вызывает change_leverage на MEXC.\n"
        "Если плечо некорректно для символа — биржа откажет."
    ),
    "entry_ticks": (
        "ОПЦИОНАЛЬНЫЙ альтернативный триггер — cross-book раскорреляция\n"
        "в тиках MEXC. Если > 0, используется вместо процентного порога.\n\n"
        "LONG на MEXC: leader.bid − mexc.ask ≥ N тиков\n"
        "SHORT на MEXC: mexc.bid − leader.ask ≥ N тиков\n\n"
        "ПО УМОЛЧАНИЮ: 0 (выключено, используется 'Вход от (%)' ниже).\n"
        "Включать если на твоём инструменте % шумит и хочется жёстче\n"
        "ограничить только по реальному cross-book спреду между биржами."
    ),
    "entry_pct": (
        "ОСНОВНОЙ триггер — минимальный знаковый разрыв\n"
        "gap = (leader − mexc) / mexc · 100% для входа:\n\n"
        "• gap > +entry_pct → leader выше → LONG на MEXC.\n"
        "• gap < −entry_pct → leader ниже → SHORT на MEXC.\n\n"
        "Меньше → чаще входы и больше шума. Больше → реже, чище.\n\n"
        "Используется когда 'Вход: раскорреляция (тиков)' = 0."
    ),
    "exit_revert": (
        "TP: количество тиков отката лидера от его экстремума,\n"
        "достигнутого после нашего входа, при котором закрываем позицию.\n\n"
        "Идея: пока лидер тянет → катаемся на нём; как только он развернулся\n"
        "→ катализатор для MEXC ослаб, фиксируемся.\n\n"
        "1 tick = тик-сайз контракта MEXC (берётся из contract/detail).\n\n"
        "0 = выключено (использовать только Convergence или SL)."
    ),
    "convergence_exit": (
        "CONV: закрытие MARKET-ом когда gap между лидером и MEXC сжался\n"
        "до указанного числа тиков или меньше — тезис раскорреляции\n"
        "отработал, цены почти сошлись, фиксируем прибыль.\n\n"
        "Для LONG (вошли потому что leader был выше MEXC):\n"
        "  закрываемся когда leader − mexc ≤ N тиков.\n"
        "Для SHORT (вошли потому что leader был ниже):\n"
        "  закрываемся когда mexc − leader ≤ N тиков.\n\n"
        "Рекомендация: 1 тик (закрываться когда поводырь уже практически\n"
        "сравнялся с MEXC). 0 = выключено."
    ),
    "max_gap": (
        "Фильтр аномалий — игнорируем разрывы шире этого значения.\n\n"
        "Защищает от проколов / технических сбоев фидов\n"
        "(например, MEXC показал 0 на пол-секунды).\n\n"
        "0 = фильтр выключен."
    ),
    "sl": (
        "Стоп-лосс в тиках MEXC: если цена MEXC уехала против нашей\n"
        "позиции на это число тиков от entry — закрываемся немедленно.\n\n"
        "Для LONG: sl_hit ⇔ (entry − mexc_bid) ≥ sl_ticks · tick.\n"
        "Для SHORT: sl_hit ⇔ (mexc_ask − entry) ≥ sl_ticks · tick."
    ),
    "cooldown": (
        "Пауза в секундах после каждого закрытия позиции,\n"
        "в течение которой бот не открывает новых сделок.\n\n"
        "Защищает от мгновенного re-entry в нестабильном рынке."
    ),
    "max_loss": (
        "Лимит совокупного реализованного убытка (USDT).\n\n"
        "При достижении этого убытка бот перестаёт входить в новые сделки\n"
        "(текущая позиция, если есть, продолжает обрабатываться по TP/SL).\n\n"
        "0 = выключено."
    ),
    "max_trades": (
        "Лимит количества сделок за сессию.\n"
        "При достижении этого числа бот не открывает новых позиций.\n\n"
        "0 = выключено."
    ),
    "order_type": (
        "Тип ордера на MEXC futures:\n\n"
        "• IOC-LIMIT — РЕКОМЕНДУЕТСЯ (по умолчанию). В связке со Слиппеджем\n"
        "   работает как 'protected market': берёт всё что крестит нашу цену,\n"
        "   остаток отменяет. Гарантирует максимальное проскальзывание и\n"
        "   поддерживает частичный fill.\n"
        "• MARKET — по рынку, без потолка слиппеджа. На тонком стакане может\n"
        "   пробить цену сильно. Используй если рынок ликвидный.\n"
        "• LIMIT — обычный лимит; может остаться в стакане без fill.\n"
        "• POST-ONLY — мейкер-only, отменяется если стал бы тейкером.\n"
        "• FOK — fill-or-kill: либо сразу полностью, либо отмена."
    ),
    "slippage_ticks": (
        "Кеп проскальзывания в тиках для IOC-LIMIT и LIMIT.\n"
        "Для BUY: лимит = ask + N тиков; для SELL: лимит = bid − N тиков.\n\n"
        "Это и есть 'anti-spread': ордер зафилит только то, что есть в стакане\n"
        "в пределах этого запаса, остаток IOC отменит. Если рынок убежал\n"
        "дальше (чаще из-за пинга) — получаем частичный fill или ничего.\n\n"
        "Рекомендация: 2-5 тиков (жёсткий потолок). Для волатильных монет 10-20.\n"
        "Для MARKET игнорируется."
    ),
    "max_signal_age_ms": (
        "Максимальный возраст сигнала в миллисекундах от момента его\n"
        "обнаружения до отправки ордера. Если код тормознул (прокси, диск,\n"
        "GC) и сигнал устарел — пропускаем вход, чтобы не ловить старую\n"
        "картинку рынка.\n\n"
        "0 = проверка выключена. Рекомендуется 200-500 мс."
    ),
    "max_mexc_drift_ticks": (
        "Максимальный дрейф цены MEXC в тиках между моментом сигнала и\n"
        "отправкой ордера. Если MEXC сам уехал больше чем на N тиков —\n"
        "gap уже частично закрылся, вход невыгоден, пропускаем.\n\n"
        "0 = проверка выключена. Рекомендуется 1-3 тика."
    ),
    "entry_edge_ticks": (
        "Anti-slippage: привязка лимит-цены входа к стакану лидера.\n\n"
        "BUY (LONG): limit price ≤ leader.bid − N тиков\n"
        "SELL (SHORT): limit price ≥ leader.ask + N тиков\n\n"
        "Гарантирует, что на момент fill'а у нас ЕСТЬ edge в N тиков\n"
        "относительно лидера. Если MEXC уже успел сравняться с лидером\n"
        "пока ордер летел — наша лимит-цена получится non-crossing\n"
        "и IOC просто не нальёт, а не зальёт по плохой цене.\n\n"
        "0 = привязка отключена (работает только Слиппедж как потолок).\n"
        "Рекомендуется 1 тик."
    ),
    "post_fill_check_ms": (
        "Anti-slippage: задержка после успешного OPEN перед повторной\n"
        "проверкой gap'а.\n\n"
        "Если через N мс gap развернулся / схлопнулся\n"
        "(для LONG gap ≤ 0; для SHORT gap ≥ 0) — позиция моментально\n"
        "закрывается MARKET-ом. Защита от 'ушедшего поезда': лучше\n"
        "зафиксировать маленький лосс сразу, чем висеть до SL.\n\n"
        "0 = проверка выключена. Рекомендуется 50-200 мс."
    ),
    "close_order_type": (
        "Тип ордера при закрытии позиции (TP / SL / CONV):\n\n"
        "• MARKET — РЕКОМЕНДУЕТСЯ (по умолчанию). Быстрейший выход сразу\n"
        "   как только сработал триггер — не рискуем застрять в позиции\n"
        "   если рынок побежал.\n"
        "• IOC-LIMIT — protected-market close со Слиппеджем. Безопаснее\n"
        "   по проскальзыванию, но может не зафилиться.\n"
        "• LIMIT / POST-ONLY — только если уверен, что успеешь ждать fill."
    ),
    "open_type": (
        "Режим маржи позиции:\n\n"
        "• ISOLATED — изолированная маржа (риск ограничен этой позицией).\n"
        "• CROSS — кросс-маржа (вся маржа аккаунта может быть использована)."
    ),
    "paper": (
        "Симуляция: реальные ордера НЕ отправляются на MEXC.\n"
        "Все сигналы и условные сделки логируются.\n\n"
        "Включено по умолчанию для безопасности — снимай галку только\n"
        "когда уверен в настройках и UID."
    ),
    "use_proxy": (
        "Использовать прокси-сервер для соединений с MEXC и biржей-лидером.\n\n"
        "Применяется к WS-фидам и к REST-запросам торговли."
    ),
    "proxy_type": (
        "Тип прокси:\n\n"
        "• HTTP — обычный HTTP CONNECT-прокси.\n"
        "• SOCKS5 — SOCKS5 (с DNS resolution на стороне прокси, rdns=true)."
    ),
    "proxy_host": "Хост прокси (IP или DNS).",
    "proxy_port": "Порт прокси (число).",
    "proxy_user": "Логин прокси (опционально).",
    "proxy_pass": "Пароль прокси (опционально, скрыт при вводе).",
}


def _make_label(text: str, *, tooltip: str | None = None) -> QLabel:
    lbl = QLabel(text)
    lbl.setMinimumWidth(220)
    if tooltip:
        lbl.setToolTip(tooltip)
    return lbl


class MainWindow(QMainWindow):
    def __init__(
        self,
        logger: Logger,
        settings: Settings,
        loop: asyncio.AbstractEventLoop,
        license_state: LicenseState | None = None,
    ) -> None:
        super().__init__()
        self.logger = logger
        self.settings = settings
        self.loop = loop
        self.engine: StrategyEngine | None = None
        # Multi-symbol mode keeps all running engines here (index 0 == primary).
        # `self.engine` aliases engines[0] for backward compatibility with the
        # heartbeat / on_revoke / cancel-all paths that still expect a single
        # engine handle.
        self.engines: list[StrategyEngine] = []
        # Latest EngineStatus per symbol — the top status panel renders the
        # primary symbol's; aggregate counters (trades_count, realized_pnl)
        # are summed across all engines.
        self._engine_statuses: dict[str, EngineStatus] = {}
        # Parallel store for extras-table rows: holds the FULL SymbolConfig
        # for each row (incl. fields not exposed inline).  Inline widget
        # values override the inline-relevant fields at read time; the
        # advanced fields here are only changed via SymbolConfigDialog.
        self._extras_data: list[SymbolConfig] = []
        self.license_state = license_state
        self._license_stop: asyncio.Event | None = None
        self._heartbeat_task: asyncio.Task | None = None

        # Status bridge — engine thread pushes via signal, GUI thread renders.
        self._status_bridge = _StatusBridge()
        self._status_bridge.status.connect(self._render_status)
        # Per-symbol bridge — emits (symbol, EngineStatus) tuples for the
        # breakdown table.
        self._per_symbol_bridge = _StatusBridge()
        self._per_symbol_bridge.status.connect(self._render_per_symbol_status)

        title_suffix = "v1.0.17"
        if license_state and license_state.type:
            title_suffix += f" — license: {license_state.type}"
        self.setWindowTitle(f"rascor — MEXC x Bybit / Binance scalper — {title_suffix}")
        self.resize(QSize(1180, 880))
        self.setStyleSheet(DARK_QSS)

        # Track the async symbol-list refresh.  Must exist BEFORE
        # _populate_from_settings since changing the leader combo there
        # now triggers _schedule_symbol_load via signal.
        self._symbol_load_task: asyncio.Task | None = None
        self._build_ui()
        self._populate_from_settings()
        self._wire_logger()
        QApplication.instance().aboutToQuit.connect(self._cancel_symbol_load)
        QApplication.instance().aboutToQuit.connect(self._cancel_heartbeat)
        self._schedule_symbol_load()
        self._start_heartbeat_loop()

    def _start_heartbeat_loop(self) -> None:
        """Start the background license heartbeat task.

        Runs forever while the bot is up.  On revoke / ban / hardware
        mismatch / offline-grace expiry the callback closes positions,
        stops the engine, shows a popup and quits the application.
        """
        if self.license_state is None:
            return
        self._license_stop = asyncio.Event()
        self._heartbeat_task = self.loop.create_task(
            heartbeat_loop(
                self.license_state,
                self._on_license_revoked,
                self._license_stop,
            )
        )

    def _cancel_heartbeat(self) -> None:
        if self._license_stop is not None:
            self._license_stop.set()
        if self._heartbeat_task is not None:
            self._heartbeat_task.cancel()

    async def _on_license_revoked(self, reason: str) -> None:
        """Called from the heartbeat loop when the server tells us NO."""
        self.logger.log(f"!!! LICENSE REVOKED: {reason}.  Closing positions, stopping bot.")
        engs = list(self.engines)
        for eng in engs:
            try:
                await eng.stop()
            except Exception as e:  # noqa: BLE001
                self.logger.log(f"license: engine stop failed ({eng.settings.symbol}): {e!r}")
        self.engines = []
        self.engine = None
        # Show popup on Qt thread then quit.
        try:
            QMessageBox.critical(
                self,
                "Лицензия отозвана",
                f"Сервер лицензий запретил работу:\n\n{reason}\n\n"
                "Программа закрывается.",
            )
        except Exception:
            pass
        QApplication.quit()

    # ---- UI construction ----

    def _build_ui(self) -> None:
        central = QWidget()
        self.setCentralWidget(central)
        outer = QVBoxLayout(central)
        outer.setContentsMargins(12, 12, 12, 12)
        outer.setSpacing(10)

        # ---- status panel (top) ----
        outer.addWidget(self._build_status_panel())
        outer.addWidget(self._build_per_symbol_panel())

        splitter = QSplitter(Qt.Orientation.Vertical)
        outer.addWidget(splitter)

        # --- form panel ---
        form_widget = QWidget()
        form = QFormLayout(form_widget)
        form.setLabelAlignment(Qt.AlignmentFlag.AlignLeft)
        form.setFormAlignment(Qt.AlignmentFlag.AlignTop)
        form.setHorizontalSpacing(16)
        form.setVerticalSpacing(8)

        self.uids_edit = QPlainTextEdit()
        self.uids_edit.setPlaceholderText(
            "u_id (WEB...) cookie value from logged-in mexc.com session.\n"
            "Multi-account: one UID per line — каждая сделка пойдёт на все аккаунты параллельно."
        )
        self.uids_edit.setToolTip(TOOLTIPS["uid"])
        # Compact multiline (up to ~5 visible lines).
        self.uids_edit.setFixedHeight(96)
        self.connect_btn = QPushButton("Подключить")
        self.connect_btn.setToolTip(
            "Тестовое подключение к MEXC по введённым UID-ам (через прокси если включено).\n"
            "Делает один приватный запрос /account/asset/USDT для КАЖДОГО UID и\n"
            "проверяет авторизацию.  Справа покажет суммарный статус: «N OK / M ошибок».\n"
            "Под каждым проблемным UID будет конкретная причина в логе."
        )
        self.connect_btn.setFixedWidth(110)
        self.cancel_all_btn = QPushButton("Снять лимитки")
        self.cancel_all_btn.setToolTip(
            "Снять ВСЕ открытые лимитки на ВСЕХ введённых UID-ах (любой символ).\n"
            "Работает в любом режиме (бот запущен или нет) — нужен только\n"
            "хотя бы один заполненный UID и интернет до MEXC.\n"
            "Полезно если бот не успел снять лимитку или она «зависла» в стакане."
        )
        self.cancel_all_btn.setFixedWidth(140)
        self.connect_status = QLabel("не подключено")
        self.connect_status.setStyleSheet("color: #909090;")
        self.connect_status.setToolTip(
            "Состояние авторизации на MEXC по всем UID-ам.\n"
            "Серый = не пробовали, зелёный = все OK, красный = есть ошибки."
        )
        # Layout: text area on top, button + status under it (right-aligned).
        uid_row = QWidget()
        uid_v = QVBoxLayout(uid_row)
        uid_v.setContentsMargins(0, 0, 0, 0)
        uid_v.setSpacing(4)
        uid_v.addWidget(self.uids_edit)
        uid_btn_row = QHBoxLayout()
        uid_btn_row.setContentsMargins(0, 0, 0, 0)
        uid_btn_row.setSpacing(8)
        uid_btn_row.addStretch(1)
        uid_btn_row.addWidget(self.cancel_all_btn)
        uid_btn_row.addWidget(self.connect_btn)
        uid_btn_row.addWidget(self.connect_status)
        uid_v.addLayout(uid_btn_row)
        form.addRow(_make_label("UIDs (1 per line):", tooltip=TOOLTIPS["uid"]), uid_row)

        self.leader_combo = QComboBox()
        self.leader_combo.addItems(["BYBIT", "BINANCE"])
        self.leader_combo.setToolTip(TOOLTIPS["leader"])
        form.addRow(_make_label("Reference exchange:", tooltip=TOOLTIPS["leader"]), self.leader_combo)

        self.symbol_combo = QComboBox()
        self.symbol_combo.setEditable(False)
        self.symbol_combo.setMaxVisibleItems(30)
        # Pre-populate with a small fallback list so the dropdown is usable
        # immediately, before the async MEXC ∩ Bybit fetch completes.
        self.symbol_combo.addItems(_FALLBACK_SYMBOLS)
        self.symbol_combo.setToolTip(TOOLTIPS["symbol"])
        form.addRow(_make_label("Symbol:", tooltip=TOOLTIPS["symbol"]), self.symbol_combo)

        # Volume range — random uniform [min, max] per trade per account.
        self.volume_min_spin = QDoubleSpinBox()
        self.volume_min_spin.setRange(0.0, 1_000_000.0)
        self.volume_min_spin.setDecimals(2)
        self.volume_min_spin.setSingleStep(1.0)
        self.volume_min_spin.setToolTip(TOOLTIPS["volume"])
        self.volume_max_spin = QDoubleSpinBox()
        self.volume_max_spin.setRange(0.0, 1_000_000.0)
        self.volume_max_spin.setDecimals(2)
        self.volume_max_spin.setSingleStep(1.0)
        self.volume_max_spin.setToolTip(TOOLTIPS["volume"])
        vol_row = QWidget()
        vol_layout = QHBoxLayout(vol_row)
        vol_layout.setContentsMargins(0, 0, 0, 0)
        vol_layout.setSpacing(8)
        vol_layout.addWidget(QLabel("min"))
        vol_layout.addWidget(self.volume_min_spin, 1)
        vol_layout.addWidget(QLabel("max"))
        vol_layout.addWidget(self.volume_max_spin, 1)
        form.addRow(
            _make_label("Volume (USDT, range):", tooltip=TOOLTIPS["volume"]),
            vol_row,
        )

        self.leverage_spin = QSpinBox()
        self.leverage_spin.setRange(1, 500)
        self.leverage_spin.setToolTip(TOOLTIPS["leverage"])
        form.addRow(_make_label("Leverage:", tooltip=TOOLTIPS["leverage"]), self.leverage_spin)

        # Hidden — tick-based entry was removed in favour of the percentage
        # trigger.  Spinbox kept (off-form) so settings load/save still work.
        self.entry_ticks_spin = QSpinBox()
        self.entry_ticks_spin.setRange(0, 1_000_000)
        self.entry_ticks_spin.hide()

        self.entry_pct_spin = QDoubleSpinBox()
        self.entry_pct_spin.setDecimals(4)
        self.entry_pct_spin.setRange(0.0, 50.0)
        self.entry_pct_spin.setSingleStep(0.01)
        self.entry_pct_spin.setToolTip(TOOLTIPS["entry_pct"])
        form.addRow(
            _make_label("Вход от (%):", tooltip=TOOLTIPS["entry_pct"]),
            self.entry_pct_spin,
        )

        self.exit_revert_spin = QSpinBox()
        self.exit_revert_spin.setRange(0, 1_000_000)
        self.exit_revert_spin.setToolTip(TOOLTIPS["exit_revert"])
        form.addRow(
            _make_label("Выход: откат лидера (тиков):", tooltip=TOOLTIPS["exit_revert"]),
            self.exit_revert_spin,
        )

        self.convergence_exit_spin = QSpinBox()
        self.convergence_exit_spin.setRange(0, 1_000_000)
        self.convergence_exit_spin.setToolTip(TOOLTIPS["convergence_exit"])
        form.addRow(
            _make_label(
                "Выход по сходимости (тиков, 0=off):",
                tooltip=TOOLTIPS["convergence_exit"],
            ),
            self.convergence_exit_spin,
        )

        self.max_gap_spin = QDoubleSpinBox()
        self.max_gap_spin.setDecimals(4)
        self.max_gap_spin.setRange(0.0, 100.0)
        self.max_gap_spin.setSingleStep(0.1)
        self.max_gap_spin.setToolTip(TOOLTIPS["max_gap"])
        form.addRow(_make_label("Макс. разрыв (%, 0=off):", tooltip=TOOLTIPS["max_gap"]), self.max_gap_spin)

        self.sl_spin = QSpinBox()
        self.sl_spin.setRange(0, 1_000_000)
        self.sl_spin.setToolTip(TOOLTIPS["sl"])
        form.addRow(_make_label("Стоп-лосс (тиков):", tooltip=TOOLTIPS["sl"]), self.sl_spin)

        self.sl_pct_spin = QDoubleSpinBox()
        self.sl_pct_spin.setRange(0.0, 100.0)
        self.sl_pct_spin.setDecimals(3)
        self.sl_pct_spin.setSingleStep(0.05)
        self.sl_pct_spin.setToolTip(
            "Авто стоп-лосс по % от номинала позиции.\n"
            "0.5 = закрываемся когда unrealized PnL ≤ −0.5% от позиции.\n"
            "0 = выключено. Считается агрегатно по всем аккаунтам.\n"
            "Сработает раньше чем `Стоп-лосс (тиков)` если просадка достигнет порога первой."
        )
        form.addRow(
            _make_label("SL %, 0=off:", tooltip=self.sl_pct_spin.toolTip()),
            self.sl_pct_spin,
        )

        self.sl_usdt_spin = QDoubleSpinBox()
        self.sl_usdt_spin.setRange(0.0, 1_000_000.0)
        self.sl_usdt_spin.setDecimals(2)
        self.sl_usdt_spin.setSingleStep(0.50)
        self.sl_usdt_spin.setToolTip(
            "Авто стоп-лосс по абсолютному убытку в USDT/USDC.\n"
            "2.0 = закрываемся когда суммарный PnL ≤ −2.00 USDT (по всем аккаунтам).\n"
            "0 = выключено."
        )
        form.addRow(
            _make_label("SL USDT, 0=off:", tooltip=self.sl_usdt_spin.toolTip()),
            self.sl_usdt_spin,
        )

        self.cooldown_spin = QDoubleSpinBox()
        self.cooldown_spin.setRange(0.0, 3600.0)
        self.cooldown_spin.setDecimals(1)
        self.cooldown_spin.setSingleStep(0.5)
        self.cooldown_spin.setToolTip(TOOLTIPS["cooldown"])
        form.addRow(_make_label("Cooldown (sec):", tooltip=TOOLTIPS["cooldown"]), self.cooldown_spin)

        self.max_loss_spin = QDoubleSpinBox()
        self.max_loss_spin.setRange(0.0, 1_000_000.0)
        self.max_loss_spin.setDecimals(2)
        self.max_loss_spin.setToolTip(TOOLTIPS["max_loss"])
        form.addRow(_make_label("Max loss (USDT, 0 = off):", tooltip=TOOLTIPS["max_loss"]), self.max_loss_spin)

        self.max_trades_spin = QSpinBox()
        self.max_trades_spin.setRange(0, 1_000_000)
        self.max_trades_spin.setToolTip(TOOLTIPS["max_trades"])
        form.addRow(_make_label("Max trades (0 = off):", tooltip=TOOLTIPS["max_trades"]), self.max_trades_spin)

        self.order_type_combo = QComboBox()
        self.order_type_combo.addItems(
            ["LIMIT-CANCEL", "IOC-LIMIT", "MARKET", "LIMIT", "POST-ONLY", "FOK"]
        )
        self.order_type_combo.setToolTip(TOOLTIPS["order_type"])
        form.addRow(
            _make_label("Open order type:", tooltip=TOOLTIPS["order_type"]),
            self.order_type_combo,
        )

        self.close_order_type_combo = QComboBox()
        self.close_order_type_combo.addItems(
            ["MARKET", "IOC-LIMIT", "LIMIT", "POST-ONLY", "FOK"]
        )
        self.close_order_type_combo.setToolTip(TOOLTIPS["close_order_type"])
        form.addRow(
            _make_label("Close order type:", tooltip=TOOLTIPS["close_order_type"]),
            self.close_order_type_combo,
        )

        self.slippage_spin = QSpinBox()
        self.slippage_spin.setRange(0, 1_000_000)
        self.slippage_spin.setToolTip(TOOLTIPS["slippage_ticks"])
        form.addRow(
            _make_label("Слиппедж (тиков):", tooltip=TOOLTIPS["slippage_ticks"]),
            self.slippage_spin,
        )

        # Hidden — staleness-by-age filter was removed.  Spinbox stays
        # off-form so settings load/save still work.
        self.max_signal_age_spin = QSpinBox()
        self.max_signal_age_spin.setRange(0, 60_000)
        self.max_signal_age_spin.setSingleStep(50)
        self.max_signal_age_spin.hide()

        self.max_mexc_drift_spin = QSpinBox()
        self.max_mexc_drift_spin.setRange(0, 10_000)
        self.max_mexc_drift_spin.setToolTip(TOOLTIPS["max_mexc_drift_ticks"])
        form.addRow(
            _make_label("Макс. сдвиг MEXC (тиков):", tooltip=TOOLTIPS["max_mexc_drift_ticks"]),
            self.max_mexc_drift_spin,
        )

        self.entry_edge_spin = QSpinBox()
        self.entry_edge_spin.setRange(0, 10_000)
        self.entry_edge_spin.setToolTip(TOOLTIPS["entry_edge_ticks"])
        form.addRow(
            _make_label(
                "Entry edge (тиков):",
                tooltip=TOOLTIPS["entry_edge_ticks"],
            ),
            self.entry_edge_spin,
        )

        self.auto_cancel_spin = QDoubleSpinBox()
        self.auto_cancel_spin.setRange(0.0, 600.0)
        self.auto_cancel_spin.setDecimals(1)
        self.auto_cancel_spin.setSingleStep(0.5)
        self.auto_cancel_spin.setToolTip(
            "Авто-снятие висящих лимиток.  Каждые N секунд бот опрашивает "
            "MEXC `open_orders` по выбранному символу на всех аккаунтах и "
            "отменяет любые висящие лимитные заявки.\n\n"
            "Это страховочная сеть от орфан-лимиток, которые штатный "
            "cancel-after-timeout мог не убрать (сбой сети, race condition).\n\n"
            "По умолчанию 2.0 сек.  0 = выключить.  Не работает пока бот в "
            "позиции (чтобы не мешать active entry/exit logic)."
        )
        form.addRow(
            _make_label(
                "Auto-cancel orphan limits (сек, 0=off):",
                tooltip=self.auto_cancel_spin.toolTip(),
            ),
            self.auto_cancel_spin,
        )

        self.entry_cancel_spin = QSpinBox()
        self.entry_cancel_spin.setRange(50, 60_000)
        self.entry_cancel_spin.setSingleStep(50)
        self.entry_cancel_spin.setToolTip(
            "Для LIMIT-CANCEL: бот ждёт fill этой лимитки N МИЛЛИСЕКУНД "
            "(1000 мс = 1 сек), иначе явно отменяет ордер на бирже.\n\n"
            "Рекомендуемые значения:\n"
            "  • быстрый рынок: 200–300\n"
            "  • средний: 500 (по умолчанию)\n"
            "  • медленная сеть: 800–1000\n\n"
            "ВНИМАНИЕ: значения > 2000 (т.е. > 2 сек) держат лимитку в "
            "стакане очень долго и могут зафилиться по плохой цене после "
            "схлопывания gap'а. Не рекомендуется."
        )
        form.addRow(
            _make_label(
                "Cancel timeout (мс, 1000=1сек):",
                tooltip=self.entry_cancel_spin.toolTip(),
            ),
            self.entry_cancel_spin,
        )

        self.post_fill_check_spin = QSpinBox()
        self.post_fill_check_spin.setRange(0, 60_000)
        self.post_fill_check_spin.setSingleStep(50)
        self.post_fill_check_spin.setToolTip(TOOLTIPS["post_fill_check_ms"])
        form.addRow(
            _make_label(
                "Post-fill sanity (мс, 0=off):",
                tooltip=TOOLTIPS["post_fill_check_ms"],
            ),
            self.post_fill_check_spin,
        )

        # ---- arm-after-convergence ----
        self.arm_after_conv_cb = QCheckBox(
            "Ждать схождения перед SL/TP (arm-after-convergence)"
        )
        self.arm_after_conv_cb.setToolTip(
            "Защита от преждевременных SL.  Если ВКЛ — пока разрыв (gap%) "
            "не сожмётся до `arm_gap_factor × entry_gap`, SL-тики и TP по "
            "развороту лидера НЕ срабатывают.  Бот держит позицию пока "
            "арбитражный сигнал ещё в силе.  SL%/SL$/CONV/abort работают "
            "всегда (это аварийные стопы).\n\n"
            "Решает кейс «MEXC откатился на 1 тик, бот вышел в минус, потом "
            "цена всё равно сошлась с Бинансом».  По умолчанию ВКЛ."
        )
        form.addRow(QLabel(""), self.arm_after_conv_cb)

        self.arm_gap_factor_spin = QDoubleSpinBox()
        self.arm_gap_factor_spin.setRange(0.0, 1.0)
        self.arm_gap_factor_spin.setDecimals(2)
        self.arm_gap_factor_spin.setSingleStep(0.05)
        self.arm_gap_factor_spin.setToolTip(
            "Доля от entry_gap, при которой позиция «армируется».\n"
            "  0.5 = ждём пока gap сожмётся до половины от стартового\n"
            "  0.3 = ждём пока gap сожмётся до 30%% (агрессивнее, ждём дольше)\n"
            "  0.0 = ждём пока gap не закроется полностью (max-конверт)\n"
            "  1.0 = эквивалент «armed сразу» (фактически выключает фичу)\n"
            "По умолчанию 0.5."
        )
        form.addRow(
            _make_label(
                "Arm gap factor:",
                tooltip=self.arm_gap_factor_spin.toolTip(),
            ),
            self.arm_gap_factor_spin,
        )

        # ---- fee monitor ----
        self.fee_monitor_cb = QCheckBox(
            "Авто-стоп при изменении комиссии MEXC"
        )
        self.fee_monitor_cb.setToolTip(
            "ВКЛ: бот раз в N секунд опрашивает MEXC `contract_detail` и "
            "проверяет makerFeeRate.  Если комиссия выросла выше `Max maker "
            "fee` или над сохранённым baseline — бот ЗАКРЫВАЕТ все позиции "
            "MARKETом и выключается.\n\n"
            "Защита от случая когда MEXC снимает 0%% maker-промо с пары "
            "посередине сессии — без неё стратегия моментально становится "
            "убыточной."
        )
        form.addRow(QLabel(""), self.fee_monitor_cb)

        self.fee_monitor_period_spin = QDoubleSpinBox()
        self.fee_monitor_period_spin.setRange(5.0, 3600.0)
        self.fee_monitor_period_spin.setDecimals(0)
        self.fee_monitor_period_spin.setSingleStep(10.0)
        self.fee_monitor_period_spin.setToolTip(
            "Период опроса MEXC по комиссии (сек).  По умолчанию 60."
        )
        form.addRow(
            _make_label(
                "Fee check period (сек):",
                tooltip=self.fee_monitor_period_spin.toolTip(),
            ),
            self.fee_monitor_period_spin,
        )

        self.max_maker_fee_spin = QDoubleSpinBox()
        self.max_maker_fee_spin.setRange(0.0, 1.0)
        self.max_maker_fee_spin.setDecimals(4)
        self.max_maker_fee_spin.setSingleStep(0.0001)
        self.max_maker_fee_spin.setToolTip(
            "Максимально допустимая maker-комиссия (доля, 0.0001 = 0.01%%).\n"
            "0 = терпим только 0%% maker, любое увеличение → стоп.\n"
            "0.0001 = можно работать до 0.01%% maker.\n"
            "Любое значение maker сверху → бот закрывается."
        )
        form.addRow(
            _make_label(
                "Max maker fee (доля, 0=zero only):",
                tooltip=self.max_maker_fee_spin.toolTip(),
            ),
            self.max_maker_fee_spin,
        )

        self.open_type_combo = QComboBox()
        self.open_type_combo.addItems(["ISOLATED", "CROSS"])
        self.open_type_combo.setToolTip(TOOLTIPS["open_type"])
        form.addRow(_make_label("Open type:", tooltip=TOOLTIPS["open_type"]), self.open_type_combo)

        self.paper_mode_cb = QCheckBox("Paper mode (no real orders)")
        self.paper_mode_cb.setToolTip(TOOLTIPS["paper"])
        form.addRow(QLabel(""), self.paper_mode_cb)

        # Proxy fields are placed inside a separate collapsible block, added
        # to the outer form layout AFTER buttons.
        self.use_proxy_cb = QCheckBox("Use Proxy")
        self.use_proxy_cb.setToolTip(TOOLTIPS["use_proxy"])
        self.proxy_type_combo = QComboBox()
        self.proxy_type_combo.addItems(["HTTP", "SOCKS5"])
        self.proxy_type_combo.setToolTip(TOOLTIPS["proxy_type"])
        self.proxy_host_edit = QLineEdit()
        self.proxy_host_edit.setToolTip(TOOLTIPS["proxy_host"])
        self.proxy_port_edit = QLineEdit()
        self.proxy_port_edit.setToolTip(TOOLTIPS["proxy_port"])
        self.proxy_user_edit = QLineEdit()
        self.proxy_user_edit.setToolTip(TOOLTIPS["proxy_user"])
        self.proxy_pass_edit = QLineEdit()
        self.proxy_pass_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self.proxy_pass_edit.setToolTip(TOOLTIPS["proxy_pass"])

        # --- buttons row ---
        btn_row = QHBoxLayout()
        btn_row.setSpacing(8)
        self.start_btn = QPushButton("Start")
        self.stop_btn = QPushButton("Stop")
        self.stop_btn.setEnabled(False)
        self.save_btn = QPushButton("Save settings")
        self.refresh_symbols_btn = QPushButton("Refresh symbols")
        self.refresh_symbols_btn.setToolTip(
            "Перезапросить список символов MEXC ∩ Bybit"
        )
        btn_row.addWidget(self.start_btn)
        btn_row.addWidget(self.stop_btn)
        btn_row.addWidget(self.save_btn)
        btn_row.addWidget(self.refresh_symbols_btn)
        btn_row.addStretch(1)
        form_widget_outer = QWidget()
        form_outer = QVBoxLayout(form_widget_outer)
        form_outer.setContentsMargins(0, 0, 0, 0)
        form_outer.addWidget(form_widget)
        form_outer.addWidget(self._build_proxy_section())
        form_outer.addWidget(self._build_extra_symbols_section())
        form_outer.addLayout(btn_row)
        form_outer.addStretch(1)

        # Wrap the whole form in a vertical scroll area so the window can be
        # resized smaller than the form and the user can still reach every
        # field by scrolling.
        form_scroll = QScrollArea()
        form_scroll.setWidget(form_widget_outer)
        form_scroll.setWidgetResizable(True)
        form_scroll.setFrameShape(QFrame.Shape.NoFrame)
        form_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        form_scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)

        splitter.addWidget(form_scroll)

        # --- log panel ---
        self.log_view = QPlainTextEdit()
        self.log_view.setReadOnly(True)
        self.log_view.setMaximumBlockCount(5000)
        f = QFont("Cascadia Mono")
        f.setStyleHint(QFont.StyleHint.Monospace)
        self.log_view.setFont(f)
        splitter.addWidget(self.log_view)
        splitter.setStretchFactor(0, 3)
        splitter.setStretchFactor(1, 2)

        # --- wire signals ---
        self.start_btn.clicked.connect(self._on_start)
        self.stop_btn.clicked.connect(self._on_stop)
        self.save_btn.clicked.connect(self._on_save)
        self.refresh_symbols_btn.clicked.connect(self._schedule_symbol_load)
        # When user changes the leader exchange, refetch the MEXC ∩ leader list
        # so the symbol dropdown shows pairs that actually exist on both venues.
        self.leader_combo.currentIndexChanged.connect(
            lambda *_: self._schedule_symbol_load()
        )
        self.use_proxy_cb.toggled.connect(self._update_proxy_inputs_enabled)
        self.connect_btn.clicked.connect(self._on_connect)
        self.cancel_all_btn.clicked.connect(self._on_cancel_all)
        self.paper_mode_cb.toggled.connect(self._on_paper_toggled)

    # ---- extra-symbols editor (multi-symbol mode) ----

    _EXTRA_COLUMNS: list[str] = [
        "Enabled",
        "Symbol",
        "Leader",
        "Vol min",
        "Vol max",
        "Lev",
        "Entry %",
        "Entry ticks",
        "Exit revert",
        "SL ticks",
        "Order type",
        "Edit",
    ]

    def _build_extra_symbols_section(self) -> QWidget:
        """Multi-symbol editor.

        Shows a table of up to MAX_EXTRA_SYMBOLS additional symbols.  Every
        other per-symbol field (max_loss, max_signal_age, anti-spread,
        ARM-after-convergence, etc.) is INHERITED from the primary symbol's
        form above.  Power users who want fully independent tuning can edit
        ~/.rascor/settings.json directly — the JSON supports every field.
        """
        box = QGroupBox(f"Дополнительные монеты (до {MAX_EXTRA_SYMBOLS} помимо основной)")
        box.setToolTip(
            "Каждая строка = отдельная монета, торгуется параллельно с основной.\n"
            "Поля не указанные здесь (max_loss, anti-spread, arm-after-convergence, ...)\n"
            "наследуются из настроек ОСНОВНОЙ монеты сверху.\n"
            "Для полностью независимой настройки правь ~/.rascor/settings.json — JSON поддерживает все поля."
        )
        v = QVBoxLayout(box)
        v.setContentsMargins(8, 8, 8, 8)
        v.setSpacing(6)

        self.extras_table = QTableWidget(0, len(self._EXTRA_COLUMNS))
        self.extras_table.setHorizontalHeaderLabels(self._EXTRA_COLUMNS)
        self.extras_table.verticalHeader().setVisible(False)
        self.extras_table.horizontalHeader().setStretchLastSection(False)
        for i in range(len(self._EXTRA_COLUMNS)):
            mode = QHeaderView.ResizeMode.ResizeToContents
            self.extras_table.horizontalHeader().setSectionResizeMode(i, mode)
        self.extras_table.setMinimumHeight(160)
        v.addWidget(self.extras_table)

        row = QHBoxLayout()
        row.setContentsMargins(0, 0, 0, 0)
        self.add_symbol_btn = QPushButton("+ Добавить монету")
        self.add_symbol_btn.setToolTip(
            "Добавить ещё одну монету.  По умолчанию копируются настройки основной "
            "монеты, дальше можно менять прямо в таблице."
        )
        self.add_symbol_btn.clicked.connect(self._on_add_extra_symbol)
        self.remove_symbol_btn = QPushButton("− Удалить выделенную")
        self.remove_symbol_btn.clicked.connect(self._on_remove_extra_symbol)
        row.addWidget(self.add_symbol_btn)
        row.addWidget(self.remove_symbol_btn)
        row.addStretch(1)
        v.addLayout(row)
        return box

    def _on_add_extra_symbol(self) -> None:
        if self.extras_table.rowCount() >= MAX_EXTRA_SYMBOLS:
            QMessageBox.information(
                self,
                "Лимит",
                f"Максимум {MAX_EXTRA_SYMBOLS} дополнительных монет.\n"
                "Удали одну из существующих чтобы добавить новую.",
            )
            return
        # Seed defaults from the current primary form (so a freshly added
        # row already has reasonable values).
        try:
            primary = self._read_primary_symbol_config()
        except Exception:
            primary = SymbolConfig()
        primary.symbol = ""  # force the user to pick a symbol
        self._append_extra_row(primary)

    def _on_remove_extra_symbol(self) -> None:
        rows = sorted({i.row() for i in self.extras_table.selectedIndexes()}, reverse=True)
        if not rows:
            return
        for r in rows:
            self.extras_table.removeRow(r)
            if 0 <= r < len(self._extras_data):
                self._extras_data.pop(r)

    def _append_extra_row(self, sc: SymbolConfig) -> None:
        r = self.extras_table.rowCount()
        self.extras_table.insertRow(r)

        enabled_cb = QCheckBox()
        enabled_cb.setChecked(sc.enabled)
        enabled_w = QWidget()
        lay = QHBoxLayout(enabled_w)
        lay.setContentsMargins(8, 0, 8, 0)
        lay.addWidget(enabled_cb)
        lay.addStretch(1)
        self.extras_table.setCellWidget(r, 0, enabled_w)
        # Stash the checkbox as a property of the row widget so we can find
        # it later in _read_extra_rows.
        enabled_w.setProperty("rascor_checkbox", True)
        enabled_w._cb = enabled_cb  # type: ignore[attr-defined]

        symbol_combo = QComboBox()
        symbol_combo.setEditable(True)
        try:
            symbol_combo.addItems(_FALLBACK_SYMBOLS)
        except Exception:
            pass
        if sc.symbol:
            symbol_combo.setEditText(sc.symbol)
        self.extras_table.setCellWidget(r, 1, symbol_combo)

        leader_combo = QComboBox()
        leader_combo.addItems(["BYBIT", "BINANCE"])
        leader_combo.setCurrentText(sc.leader_exchange or "BYBIT")
        self.extras_table.setCellWidget(r, 2, leader_combo)

        vol_min = QDoubleSpinBox()
        vol_min.setRange(0.0, 1_000_000.0)
        vol_min.setDecimals(2)
        vol_min.setValue(float(sc.volume_min_usdt))
        self.extras_table.setCellWidget(r, 3, vol_min)

        vol_max = QDoubleSpinBox()
        vol_max.setRange(0.0, 1_000_000.0)
        vol_max.setDecimals(2)
        vol_max.setValue(float(sc.volume_max_usdt))
        self.extras_table.setCellWidget(r, 4, vol_max)

        lev = QSpinBox()
        lev.setRange(1, 500)
        lev.setValue(int(sc.leverage))
        self.extras_table.setCellWidget(r, 5, lev)

        entry_pct = QDoubleSpinBox()
        entry_pct.setRange(0.0, 50.0)
        entry_pct.setDecimals(4)
        entry_pct.setSingleStep(0.001)
        entry_pct.setValue(float(sc.entry_pct))
        self.extras_table.setCellWidget(r, 6, entry_pct)

        entry_ticks = QSpinBox()
        entry_ticks.setRange(0, 10_000)
        entry_ticks.setValue(int(sc.entry_ticks))
        self.extras_table.setCellWidget(r, 7, entry_ticks)

        exit_rev = QSpinBox()
        exit_rev.setRange(0, 10_000)
        exit_rev.setValue(int(sc.exit_revert_ticks))
        self.extras_table.setCellWidget(r, 8, exit_rev)

        sl_ticks = QSpinBox()
        sl_ticks.setRange(0, 10_000)
        sl_ticks.setValue(int(sc.sl_ticks))
        self.extras_table.setCellWidget(r, 9, sl_ticks)

        ot = QComboBox()
        ot.addItems(["LIMIT-CANCEL", "IOC-LIMIT", "MARKET", "LIMIT", "POST-ONLY", "FOK"])
        if sc.order_type in (ot.itemText(i) for i in range(ot.count())):
            ot.setCurrentText(sc.order_type)
        else:
            ot.setCurrentText("LIMIT-CANCEL")
        self.extras_table.setCellWidget(r, 10, ot)

        # --- Edit... button opens the full per-symbol modal ---
        edit_btn = QPushButton("✎ Edit…")
        edit_btn.setToolTip(
            "Открыть полную форму с ВСЕМИ полями этой монеты "
            "(cooldown, max_loss, anti-spread, ARM, и т.д.) — независимо от "
            "настроек основной монеты."
        )
        edit_btn.clicked.connect(
            lambda _, b=edit_btn: self._open_extra_dialog(self._row_of_widget(b))
        )
        self.extras_table.setCellWidget(r, 11, edit_btn)

        # Mirror the inline values into our parallel store; advanced fields
        # come from the caller-supplied SymbolConfig.
        from dataclasses import replace
        self._extras_data.append(replace(sc))

    def _row_of_widget(self, widget: QWidget) -> int:
        """Return the current row index whose Edit button == `widget`.

        Rows can shift when one above is deleted, so we can't bake the row
        index into the lambda — we have to look it up each click.
        """
        for r in range(self.extras_table.rowCount()):
            if self.extras_table.cellWidget(r, 11) is widget:
                return r
        return -1

    def _open_extra_dialog(self, row: int) -> None:
        if row < 0 or row >= len(self._extras_data):
            return
        # Build current SymbolConfig from inline widgets MERGED with stored
        # advanced fields, so the dialog opens with the user's latest
        # choices, not a stale snapshot.
        current = self._row_to_symbol_config(row)
        dlg = SymbolConfigDialog(current, parent=self)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        new_sc = dlg.result_config()
        if not new_sc.symbol:
            QMessageBox.warning(self, "Symbol", "Symbol не может быть пустым.")
            return
        self._extras_data[row] = new_sc
        # Push the inline-relevant fields back into the table widgets so
        # the table reflects the dialog's values.
        self._apply_symbol_config_to_row(row, new_sc)

    def _apply_symbol_config_to_row(self, r: int, sc: SymbolConfig) -> None:
        enabled_w = self.extras_table.cellWidget(r, 0)
        cb = getattr(enabled_w, "_cb", None) if enabled_w else None
        if cb is not None:
            cb.setChecked(sc.enabled)
        self.extras_table.cellWidget(r, 1).setEditText(sc.symbol)
        self.extras_table.cellWidget(r, 2).setCurrentText(sc.leader_exchange)
        self.extras_table.cellWidget(r, 3).setValue(float(sc.volume_min_usdt))
        self.extras_table.cellWidget(r, 4).setValue(float(sc.volume_max_usdt))
        self.extras_table.cellWidget(r, 5).setValue(int(sc.leverage))
        self.extras_table.cellWidget(r, 6).setValue(float(sc.entry_pct))
        self.extras_table.cellWidget(r, 7).setValue(int(sc.entry_ticks))
        self.extras_table.cellWidget(r, 8).setValue(int(sc.exit_revert_ticks))
        self.extras_table.cellWidget(r, 9).setValue(int(sc.sl_ticks))
        self.extras_table.cellWidget(r, 10).setCurrentText(sc.order_type)

    def _row_to_symbol_config(self, r: int) -> SymbolConfig:
        """Build the effective SymbolConfig for row `r`: inline widgets +
        the stored advanced fields from `self._extras_data[r]`."""
        from dataclasses import replace
        stored = self._extras_data[r] if 0 <= r < len(self._extras_data) else SymbolConfig()
        enabled_w = self.extras_table.cellWidget(r, 0)
        cb = getattr(enabled_w, "_cb", None) if enabled_w else None
        enabled = bool(cb.isChecked()) if cb else stored.enabled
        return replace(
            stored,
            enabled=enabled,
            symbol=self.extras_table.cellWidget(r, 1).currentText().strip().upper(),
            leader_exchange=self.extras_table.cellWidget(r, 2).currentText().upper(),
            volume_min_usdt=float(self.extras_table.cellWidget(r, 3).value()),
            volume_max_usdt=float(self.extras_table.cellWidget(r, 4).value()),
            leverage=int(self.extras_table.cellWidget(r, 5).value()),
            entry_pct=float(self.extras_table.cellWidget(r, 6).value()),
            entry_ticks=int(self.extras_table.cellWidget(r, 7).value()),
            exit_revert_ticks=int(self.extras_table.cellWidget(r, 8).value()),
            sl_ticks=int(self.extras_table.cellWidget(r, 9).value()),
            order_type=self.extras_table.cellWidget(r, 10).currentText(),
        )

    def _read_extra_rows(self) -> list[SymbolConfig]:
        """Parse the extras-table back into SymbolConfig objects.

        Each row carries its OWN advanced fields (stored in
        `self._extras_data[r]`).  The inline widgets override the
        inline-relevant subset on top of those advanced fields, so editing
        the table re-uses prior advanced choices, and clicking "Edit…"
        fully customises every per-symbol field for that row.

        Brand-new rows (created via the "+ Add" button) seed their advanced
        fields from the primary symbol's form values — see
        `_on_add_extra_symbol`.
        """
        result: list[SymbolConfig] = []
        for r in range(self.extras_table.rowCount()):
            sc = self._row_to_symbol_config(r)
            if not sc.symbol:
                continue  # blank row
            result.append(sc)
        return result

    def _read_primary_symbol_config(self) -> SymbolConfig:
        """Snapshot the primary symbol's form widgets into a SymbolConfig.

        Used as the inheritance source for extra-symbol rows.
        """
        return SymbolConfig(
            enabled=True,
            symbol=self.symbol_combo.currentText().strip().upper() or "UNI_USDT",
            leader_exchange=self.leader_combo.currentText().upper(),
            volume_min_usdt=float(self.volume_min_spin.value()),
            volume_max_usdt=float(self.volume_max_spin.value()),
            leverage=int(self.leverage_spin.value()),
            entry_ticks=int(self.entry_ticks_spin.value()),
            entry_pct=float(self.entry_pct_spin.value()),
            exit_revert_ticks=int(self.exit_revert_spin.value()),
            convergence_exit_ticks=int(self.convergence_exit_spin.value()),
            max_gap_pct=float(self.max_gap_spin.value()),
            sl_ticks=int(self.sl_spin.value()),
            sl_pct=float(self.sl_pct_spin.value()),
            sl_usdt=float(self.sl_usdt_spin.value()),
            cooldown_sec=float(self.cooldown_spin.value()),
            max_loss_usdt=float(self.max_loss_spin.value()),
            max_trades=int(self.max_trades_spin.value()),
            order_type=self.order_type_combo.currentText(),
            close_order_type=self.close_order_type_combo.currentText(),
            open_type=self.open_type_combo.currentText(),
            slippage_ticks=int(self.slippage_spin.value()),
            max_signal_age_ms=int(self.max_signal_age_spin.value()),
            max_mexc_drift_ticks=int(self.max_mexc_drift_spin.value()),
            entry_edge_ticks=int(self.entry_edge_spin.value()),
            entry_cancel_ms=int(self.entry_cancel_spin.value()),
            post_fill_check_ms=int(self.post_fill_check_spin.value()),
            arm_after_convergence=self.arm_after_conv_cb.isChecked(),
            arm_gap_factor=float(self.arm_gap_factor_spin.value()),
        )

    # ---- collapsible proxy section ----

    def _build_proxy_section(self) -> QWidget:
        wrapper = QFrame()
        wrapper.setObjectName("proxySection")
        wrapper.setStyleSheet(
            "QFrame#proxySection { background-color: #232323; "
            "border: 1px solid #3a3a3a; border-radius: 4px; }"
        )
        v = QVBoxLayout(wrapper)
        v.setContentsMargins(8, 6, 8, 6)
        v.setSpacing(6)

        # header with arrow toggle
        self.proxy_toggle = QToolButton()
        self.proxy_toggle.setText("▶  Прокси (SOCKS5 / HTTP)")
        self.proxy_toggle.setCheckable(True)
        self.proxy_toggle.setChecked(False)
        self.proxy_toggle.setStyleSheet(
            "QToolButton { background: transparent; border: none; "
            "color: #d0d0d0; font-weight: 600; padding: 2px 0; text-align: left; }"
            "QToolButton:hover { color: #ffffff; }"
        )
        self.proxy_toggle.setToolTip(
            "Развернуть/свернуть настройки прокси.\n"
            "Если у тебя нет прокси — оставь свёрнутым и выключенным.\n"
            "Если Bybit/MEXC геоблочены в твоей стране — разверни и включи Use Proxy."
        )
        v.addWidget(self.proxy_toggle)

        # collapsible content
        self.proxy_content = QWidget()
        cf = QFormLayout(self.proxy_content)
        cf.setLabelAlignment(Qt.AlignmentFlag.AlignLeft)
        cf.setHorizontalSpacing(16)
        cf.setVerticalSpacing(6)
        cf.setContentsMargins(18, 4, 6, 4)

        cf.addRow(QLabel(""), self.use_proxy_cb)
        cf.addRow(_make_label("Proxy Type:", tooltip=TOOLTIPS["proxy_type"]), self.proxy_type_combo)
        cf.addRow(_make_label("Proxy Host:", tooltip=TOOLTIPS["proxy_host"]), self.proxy_host_edit)
        cf.addRow(_make_label("Proxy Port:", tooltip=TOOLTIPS["proxy_port"]), self.proxy_port_edit)
        cf.addRow(_make_label("Proxy User:", tooltip=TOOLTIPS["proxy_user"]), self.proxy_user_edit)
        cf.addRow(_make_label("Proxy Pass:", tooltip=TOOLTIPS["proxy_pass"]), self.proxy_pass_edit)

        self.proxy_content.setVisible(False)
        v.addWidget(self.proxy_content)

        self.proxy_toggle.toggled.connect(self._on_proxy_toggle)
        return wrapper

    def _update_mode_badge(self, paper: bool) -> None:
        if paper:
            self.st_mode.setText("PAPER MODE")
            self.st_mode.setStyleSheet(
                "background: #ffb04a; color: #1f1f1f; font-weight: 700; "
                "padding: 2px 8px; border-radius: 4px; font-size: 11pt;"
            )
        else:
            self.st_mode.setText("REAL TRADING")
            self.st_mode.setStyleSheet(
                "background: #2ecc71; color: #1f1f1f; font-weight: 700; "
                "padding: 2px 8px; border-radius: 4px; font-size: 11pt;"
            )

    def _on_paper_toggled(self, checked: bool) -> None:
        # Live-update the badge so the user can see the consequence of the
        # toggle even before hitting Start.
        self._update_mode_badge(paper=checked)
        if not checked:
            ans = QMessageBox.warning(
                self,
                "Подтверждение реальной торговли",
                "Ты выключил Paper mode.\n\n"
                "После нажатия Start бот будет открывать и закрывать реальные "
                "позиции на твоём MEXC аккаунте по введённому UID. Возможны "
                "финансовые потери.\n\n"
                "Продолжить?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if ans != QMessageBox.StandardButton.Yes:
                # Re-enable paper mode silently
                self.paper_mode_cb.blockSignals(True)
                self.paper_mode_cb.setChecked(True)
                self.paper_mode_cb.blockSignals(False)
                self._update_mode_badge(paper=True)

    def _on_proxy_toggle(self, checked: bool) -> None:
        self.proxy_content.setVisible(checked)
        self.proxy_toggle.setText(
            "▼  Прокси (SOCKS5 / HTTP)" if checked else "▶  Прокси (SOCKS5 / HTTP)"
        )

    # ---- status panel ----

    _PER_SYMBOL_COLUMNS: tuple[str, ...] = (
        "Symbol", "Leader", "MEXC", "Gap", "Trades", "Realized PnL", "Position",
    )

    def _build_per_symbol_panel(self) -> QWidget:
        """Per-symbol status breakdown.

        Hidden by default (single-symbol mode).  When multi-symbol mode is
        active, one row per active engine is shown with its own leader /
        MEXC connection state, current gap, trades, PnL, and open position.
        """
        self.per_symbol_box = QGroupBox("Состояние по монетам")
        self.per_symbol_box.setToolTip(
            "Подробный статус каждой активной монеты в отдельности.  "
            "Появляется автоматически при запуске бота с >1 монетой."
        )
        v = QVBoxLayout(self.per_symbol_box)
        v.setContentsMargins(8, 8, 8, 8)
        v.setSpacing(4)
        self.per_symbol_table = QTableWidget(0, len(self._PER_SYMBOL_COLUMNS))
        self.per_symbol_table.setHorizontalHeaderLabels(self._PER_SYMBOL_COLUMNS)
        self.per_symbol_table.verticalHeader().setVisible(False)
        self.per_symbol_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.per_symbol_table.setSelectionMode(QTableWidget.SelectionMode.NoSelection)
        self.per_symbol_table.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        for i in range(len(self._PER_SYMBOL_COLUMNS)):
            self.per_symbol_table.horizontalHeader().setSectionResizeMode(
                i, QHeaderView.ResizeMode.ResizeToContents
            )
        self.per_symbol_table.setMinimumHeight(80)
        v.addWidget(self.per_symbol_table)
        self.per_symbol_box.setVisible(False)
        return self.per_symbol_box

    def _build_status_panel(self) -> QWidget:
        panel = QFrame()
        panel.setObjectName("statusPanel")
        panel.setFrameShape(QFrame.Shape.StyledPanel)
        panel.setStyleSheet(
            "QFrame#statusPanel { background-color: #262626; border: 1px solid #3a3a3a; "
            "border-radius: 4px; padding: 4px; }"
            "QLabel.big { font-size: 13pt; font-weight: 600; }"
            "QLabel.ok { color: #2ecc71; }"
            "QLabel.bad { color: #ff6464; }"
            "QLabel.warn { color: #ffb04a; }"
            "QLabel.muted { color: #909090; }"
        )
        grid = QGridLayout(panel)
        grid.setHorizontalSpacing(20)
        grid.setVerticalSpacing(4)
        grid.setContentsMargins(10, 8, 10, 8)

        def _hdr(text: str) -> QLabel:
            lbl = QLabel(text)
            lbl.setProperty("class", "muted")
            lbl.setStyleSheet("color: #909090; font-size: 9pt;")
            return lbl

        # row 0: headers
        grid.addWidget(_hdr("Leader"),        0, 0)
        grid.addWidget(_hdr("MEXC"),          0, 1)
        grid.addWidget(_hdr("Ping MEXC"),     0, 2)
        grid.addWidget(_hdr("Contract"),      0, 3)
        grid.addWidget(_hdr("Balance (USDT)"),0, 4)
        grid.addWidget(_hdr("Gap / Threshold"),0, 5)
        grid.addWidget(_hdr("Trades"),        0, 6)
        grid.addWidget(_hdr("Realized PnL"),  0, 7)
        grid.addWidget(_hdr("Position"),      0, 8)

        # row 1: values
        big = "font-size: 12pt;"
        big_b = "font-size: 12pt; font-weight: 600;"
        self.st_leader = QLabel("—")
        self.st_leader.setStyleSheet(big)
        self.st_mexc = QLabel("—")
        self.st_mexc.setStyleSheet(big)
        self.st_ping = QLabel("—")
        self.st_ping.setStyleSheet(big_b)
        self.st_contract = QLabel("—")
        self.st_contract.setStyleSheet(big)
        self.st_balance = QLabel("—")
        self.st_balance.setStyleSheet(big_b)
        self.st_gap = QLabel("—")
        self.st_gap.setStyleSheet(big_b)
        self.st_trades = QLabel("0")
        self.st_trades.setStyleSheet(big_b)
        self.st_pnl = QLabel("0.00 USDT")
        self.st_pnl.setStyleSheet(big_b)
        self.st_position = QLabel("—")
        self.st_position.setStyleSheet(big)

        grid.addWidget(self.st_leader,   1, 0)
        grid.addWidget(self.st_mexc,     1, 1)
        grid.addWidget(self.st_ping,     1, 2)
        grid.addWidget(self.st_contract, 1, 3)
        grid.addWidget(self.st_balance,  1, 4)
        grid.addWidget(self.st_gap,      1, 5)
        grid.addWidget(self.st_trades,   1, 6)
        grid.addWidget(self.st_pnl,      1, 7)
        grid.addWidget(self.st_position, 1, 8)

        # row 2: mode badge (left) + "why no entry" (rest of row)
        self.st_mode = QLabel("PAPER MODE")
        self.st_mode.setStyleSheet(
            "background: #ffb04a; color: #1f1f1f; font-weight: 700; "
            "padding: 2px 8px; border-radius: 4px; font-size: 11pt;"
        )
        self.st_mode.setToolTip(
            "Текущий режим работы:\n"
            "• PAPER MODE (оранжевый) — симуляция, реальные ордера не отправляются.\n"
            "• REAL TRADING (зелёный) — настоящая торговля на твоём MEXC аккаунте.\n\n"
            "Переключается галкой 'Paper mode (no real orders)' в форме."
        )
        self.st_mode.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.st_mode.setMaximumWidth(160)
        grid.addWidget(self.st_mode, 2, 0)

        self.st_reason = QLabel("Не запущен — нажми Start")
        self.st_reason.setStyleSheet("color: #c8c8c8; font-size: 11pt; padding-top: 4px;")
        self.st_reason.setWordWrap(True)
        grid.addWidget(self.st_reason, 2, 1, 1, 8)

        # tooltips for each status cell
        self.st_leader.setToolTip(
            "Состояние подключения к leader-бирже (Bybit/Binance):\n"
            "зелёный = стрим активен и обновляется,\n"
            "оранжевый = подключено, но обновлений нет >5с,\n"
            "красный = нет соединения."
        )
        self.st_mexc.setToolTip("Состояние WS-соединения с MEXC contract.")
        self.st_ping.setToolTip(
            "Round-trip пинг до MEXC API (эндпоинт /contract/ping).\n"
            "Через твой прокси если он включён.\n"
            "Обновляется каждые 3 секунды.\n\n"
            "< 100 мс — зелёный, норм для торговли.\n"
            "100-300 мс — жёлтый, терпимо.\n"
            "> 300 мс — красный, проскальзывание будет ловиться чаще;\n"
            "   увеличь Слиппедж или проверь прокси/сеть."
        )
        self.st_contract.setToolTip(
            "Метаданные контракта MEXC (tick size, vol unit, contractSize).\n"
            "Загружаются при старте через приватный REST-запрос (нужен UID)."
        )
        self.st_balance.setToolTip(
            "Баланс фьючерсного кошелька MEXC в USDT.\n"
            "Сверху — equity (cash + unrealized), снизу — available (свободная маржа).\n"
            "Обновляется каждые 5 секунд через приватный REST-запрос (нужен UID).\n"
            "В paper-mode без UID — баланс недоступен (показан прочерк)."
        )
        self.st_gap.setToolTip(
            "Текущий gap = (leader − mexc) / mexc · 100% и порог входа.\n"
            "Бот входит как только |gap| превысит порог."
        )
        self.st_trades.setToolTip("Количество закрытых сделок за сессию.")
        self.st_pnl.setToolTip("Совокупный реализованный P&L по закрытым сделкам.")
        self.st_position.setToolTip(
            "Текущая открытая позиция: сторона, объём и unrealized P&L."
        )
        self.st_reason.setToolTip(
            "Главный диагностический индикатор: либо «готов к входу»,\n"
            "либо причина почему нового входа сейчас нет."
        )

        return panel

    def _render_status(self, st: EngineStatus) -> None:
        # leader cell
        if not st.leader_connected:
            self.st_leader.setText(f"❌ {st.leader_name} — нет данных")
            self.st_leader.setStyleSheet("color: #ff6464; font-size: 12pt;")
        elif not st.leader_fresh:
            self.st_leader.setText(f"⚠ {st.leader_name} — stale ({st.leader_mid:.6f})")
            self.st_leader.setStyleSheet("color: #ffb04a; font-size: 12pt;")
        else:
            self.st_leader.setText(f"✓ {st.leader_name}  {st.leader_mid:.6f}")
            self.st_leader.setStyleSheet("color: #2ecc71; font-size: 12pt;")

        # MEXC cell
        if not st.mexc_connected:
            self.st_mexc.setText("❌ MEXC — нет данных")
            self.st_mexc.setStyleSheet("color: #ff6464; font-size: 12pt;")
        elif not st.mexc_fresh:
            self.st_mexc.setText(f"⚠ MEXC — stale ({st.mexc_mid:.6f})")
            self.st_mexc.setStyleSheet("color: #ffb04a; font-size: 12pt;")
        else:
            self.st_mexc.setText(f"✓ MEXC  {st.mexc_mid:.6f}")
            self.st_mexc.setStyleSheet("color: #2ecc71; font-size: 12pt;")

        # ping cell
        if st.mexc_ping_ms is None:
            if st.mexc_ping_error:
                self.st_ping.setText("⚠ err")
                self.st_ping.setStyleSheet("color: #ff6464; font-size: 12pt; font-weight: 600;")
                self.st_ping.setToolTip(f"Пинг не удался: {st.mexc_ping_error[:200]}")
            else:
                self.st_ping.setText("—")
                self.st_ping.setStyleSheet("color: #909090; font-size: 11pt;")
        else:
            ms = st.mexc_ping_ms
            if ms < 100:
                color = "#2ecc71"
            elif ms < 300:
                color = "#ffb04a"
            else:
                color = "#ff6464"
            self.st_ping.setText(f"{ms:.0f} ms")
            self.st_ping.setStyleSheet(f"color: {color}; font-size: 12pt; font-weight: 600;")

        # mode badge
        self._update_mode_badge(st.paper_mode)

        # contract cell
        if st.contract_loaded:
            self.st_contract.setText("✓ загружен")
            self.st_contract.setStyleSheet("color: #2ecc71; font-size: 12pt;")
        else:
            self.st_contract.setText("⚠ нет (paper)")
            self.st_contract.setStyleSheet("color: #ffb04a; font-size: 12pt;")

        # balance cell
        if st.balance_equity is not None:
            avail = st.balance_available if st.balance_available is not None else 0.0
            self.st_balance.setTextFormat(Qt.TextFormat.RichText)
            self.st_balance.setText(
                f"<span style='font-size:12pt;font-weight:600;color:#2ecc71'>"
                f"{st.balance_equity:.4f}</span>"
                f"<br><span style='font-size:9pt;color:#909090'>avail {avail:.4f}</span>"
            )
        elif st.balance_error:
            self.st_balance.setTextFormat(Qt.TextFormat.PlainText)
            self.st_balance.setText("⚠ ошибка")
            self.st_balance.setStyleSheet("color: #ff6464; font-size: 12pt;")
            self.st_balance.setToolTip(
                f"Не удалось получить баланс: {st.balance_error[:200]}"
            )
        else:
            self.st_balance.setTextFormat(Qt.TextFormat.PlainText)
            self.st_balance.setText("— (нужен UID)")
            self.st_balance.setStyleSheet("color: #909090; font-size: 11pt;")

        # gap cell — show tick-gap primary (cross-book), then % as secondary.
        if st.entry_ticks > 0:
            best_tick = max(st.long_gap_ticks, st.short_gap_ticks)
            side_hint = "L" if st.long_gap_ticks >= st.short_gap_ticks else "S"
            self.st_gap.setText(
                f"{side_hint} {best_tick:+.1f}t  /  порог {st.entry_ticks}t"
                f"<br><span style='font-size:9pt;color:#909090'>"
                f"pct {st.gap_pct:+.4f}%</span>"
            )
            self.st_gap.setTextFormat(Qt.TextFormat.RichText)
            ok = best_tick >= st.entry_ticks
        else:
            self.st_gap.setTextFormat(Qt.TextFormat.PlainText)
            self.st_gap.setText(f"{st.gap_pct:+.4f}%  /  ±{st.entry_pct:.4f}%")
            ok = abs(st.gap_pct) >= st.entry_pct and st.entry_pct > 0
        if ok:
            self.st_gap.setStyleSheet("color: #2ecc71; font-size: 12pt; font-weight: 600;")
        else:
            self.st_gap.setStyleSheet("color: #c8c8c8; font-size: 12pt; font-weight: 600;")

        # counters
        self.st_trades.setText(str(st.trades_count))
        self.st_pnl.setText(f"{st.realized_pnl:+.4f} USDT")
        if st.realized_pnl > 0:
            self.st_pnl.setStyleSheet("color: #2ecc71; font-size: 12pt; font-weight: 600;")
        elif st.realized_pnl < 0:
            self.st_pnl.setStyleSheet("color: #ff6464; font-size: 12pt; font-weight: 600;")
        else:
            self.st_pnl.setStyleSheet("color: #c8c8c8; font-size: 12pt; font-weight: 600;")

        # position
        if st.position_side:
            color = "#2ecc71" if st.position_pnl >= 0 else "#ff6464"
            self.st_position.setText(
                f"{st.position_side}  uPnL={st.position_pnl:+.4f}"
            )
            self.st_position.setStyleSheet(f"color: {color}; font-size: 12pt;")
        else:
            self.st_position.setText("—")
            self.st_position.setStyleSheet("color: #c8c8c8; font-size: 12pt;")

        # reason
        if st.position_side:
            conv = self.settings.convergence_exit_ticks
            parts = []
            if self.settings.exit_revert_ticks > 0:
                parts.append(
                    f"откат лидера на {self.settings.exit_revert_ticks} тиков (TP)"
                )
            if conv > 0:
                parts.append(f"сжатие gap до ≤{conv} тика (CONV)")
            if self.settings.sl_ticks > 0:
                parts.append(
                    f"уход MEXC на {self.settings.sl_ticks} тиков против (SL)"
                )
            self.st_reason.setText(
                f"В позиции {st.position_side}: ждём " + ", либо ".join(parts)
                if parts else f"В позиции {st.position_side}"
            )
            self.st_reason.setStyleSheet("color: #4286ff; font-size: 11pt; padding-top: 4px;")
        else:
            self.st_reason.setText(st.why_no_entry or "—")
            ok = "готов к входу" in st.why_no_entry
            color = "#2ecc71" if ok else "#c8c8c8"
            self.st_reason.setStyleSheet(f"color: {color}; font-size: 11pt; padding-top: 4px;")

    # ---- settings <-> ui ----

    def _populate_from_settings(self) -> None:
        s = self.settings
        self.uids_edit.setPlainText("\n".join(s.uids))
        idx = self.leader_combo.findText(s.leader_exchange.upper())
        if idx >= 0:
            self.leader_combo.setCurrentIndex(idx)
        # Symbol is non-editable now: ensure saved value is in the dropdown.
        if s.symbol and self.symbol_combo.findText(s.symbol) < 0:
            self.symbol_combo.insertItem(0, s.symbol)
        if s.symbol:
            self.symbol_combo.setCurrentText(s.symbol)
        self.volume_min_spin.setValue(s.volume_min_usdt)
        self.volume_max_spin.setValue(s.volume_max_usdt)
        self.leverage_spin.setValue(s.leverage)
        # Force these hidden filters to 0 regardless of saved value — they
        # were removed from the UI and shouldn't gate trades.
        self.entry_ticks_spin.setValue(0)
        self.entry_pct_spin.setValue(s.entry_pct)
        self.exit_revert_spin.setValue(s.exit_revert_ticks)
        self.convergence_exit_spin.setValue(int(s.convergence_exit_ticks))
        self.max_gap_spin.setValue(s.max_gap_pct)
        self.sl_spin.setValue(s.sl_ticks)
        self.sl_pct_spin.setValue(float(s.sl_pct or 0.0))
        self.sl_usdt_spin.setValue(float(s.sl_usdt or 0.0))
        self.cooldown_spin.setValue(s.cooldown_sec)
        self.max_loss_spin.setValue(s.max_loss_usdt)
        self.max_trades_spin.setValue(s.max_trades)
        idx = self.order_type_combo.findText(s.order_type)
        if idx >= 0:
            self.order_type_combo.setCurrentIndex(idx)
        idx = self.close_order_type_combo.findText(s.close_order_type)
        if idx >= 0:
            self.close_order_type_combo.setCurrentIndex(idx)
        self.slippage_spin.setValue(s.slippage_ticks)
        # Hidden — force to 0 (filter removed).
        self.max_signal_age_spin.setValue(0)
        self.max_mexc_drift_spin.setValue(int(s.max_mexc_drift_ticks))
        self.entry_edge_spin.setValue(int(s.entry_edge_ticks))
        self.entry_cancel_spin.setValue(int(s.entry_cancel_ms))
        self.auto_cancel_spin.setValue(float(s.auto_cancel_period_sec or 0.0))
        self.post_fill_check_spin.setValue(int(s.post_fill_check_ms))
        self.arm_after_conv_cb.setChecked(bool(s.arm_after_convergence))
        self.arm_gap_factor_spin.setValue(float(s.arm_gap_factor or 0.0))
        self.fee_monitor_cb.setChecked(bool(s.fee_monitor_enabled))
        self.fee_monitor_period_spin.setValue(float(s.fee_monitor_period_sec or 60.0))
        self.max_maker_fee_spin.setValue(float(s.max_maker_fee_rate or 0.0))
        self.open_type_combo.setCurrentIndex(0 if s.open_type.upper() == "ISOLATED" else 1)
        # Set paper mode without firing the confirmation popup.
        self.paper_mode_cb.blockSignals(True)
        self.paper_mode_cb.setChecked(s.paper_mode)
        self.paper_mode_cb.blockSignals(False)
        self._update_mode_badge(paper=s.paper_mode)
        self.use_proxy_cb.setChecked(s.use_proxy)
        idx = self.proxy_type_combo.findText(s.proxy_type.upper())
        if idx >= 0:
            self.proxy_type_combo.setCurrentIndex(idx)
        self.proxy_host_edit.setText(s.proxy_host)
        self.proxy_port_edit.setText(s.proxy_port)
        self.proxy_user_edit.setText(s.proxy_user)
        self.proxy_pass_edit.setText(s.proxy_pass)
        self._update_proxy_inputs_enabled(s.use_proxy)
        # Load extra symbols into the table.
        if hasattr(self, "extras_table"):
            self.extras_table.setRowCount(0)
            self._extras_data.clear()
            for sc in s.symbol_configs[:MAX_EXTRA_SYMBOLS]:
                self._append_extra_row(sc)

    def _read_uids(self) -> list[str]:
        raw = self.uids_edit.toPlainText()
        seen: set[str] = set()
        out: list[str] = []
        for line in raw.splitlines():
            v = line.strip()
            if not v or v in seen:
                continue
            seen.add(v)
            out.append(v)
        return out

    def _read_settings(self) -> Settings:
        return Settings(
            uids=self._read_uids(),
            symbol=self.symbol_combo.currentText().strip().upper() or "UNI_USDT",
            leader_exchange=self.leader_combo.currentText().upper(),
            volume_min_usdt=float(self.volume_min_spin.value()),
            volume_max_usdt=float(self.volume_max_spin.value()),
            leverage=int(self.leverage_spin.value()),
            entry_ticks=int(self.entry_ticks_spin.value()),
            entry_pct=float(self.entry_pct_spin.value()),
            exit_revert_ticks=int(self.exit_revert_spin.value()),
            convergence_exit_ticks=int(self.convergence_exit_spin.value()),
            max_gap_pct=float(self.max_gap_spin.value()),
            sl_ticks=int(self.sl_spin.value()),
            sl_pct=float(self.sl_pct_spin.value()),
            sl_usdt=float(self.sl_usdt_spin.value()),
            cooldown_sec=float(self.cooldown_spin.value()),
            max_loss_usdt=float(self.max_loss_spin.value()),
            max_trades=int(self.max_trades_spin.value()),
            order_type=self.order_type_combo.currentText(),
            close_order_type=self.close_order_type_combo.currentText(),
            slippage_ticks=int(self.slippage_spin.value()),
            max_signal_age_ms=int(self.max_signal_age_spin.value()),
            max_mexc_drift_ticks=int(self.max_mexc_drift_spin.value()),
            entry_edge_ticks=int(self.entry_edge_spin.value()),
            entry_cancel_ms=int(self.entry_cancel_spin.value()),
            auto_cancel_period_sec=float(self.auto_cancel_spin.value()),
            post_fill_check_ms=int(self.post_fill_check_spin.value()),
            arm_after_convergence=self.arm_after_conv_cb.isChecked(),
            arm_gap_factor=float(self.arm_gap_factor_spin.value()),
            fee_monitor_enabled=self.fee_monitor_cb.isChecked(),
            fee_monitor_period_sec=float(self.fee_monitor_period_spin.value()),
            max_maker_fee_rate=float(self.max_maker_fee_spin.value()),
            open_type=self.open_type_combo.currentText(),
            paper_mode=self.paper_mode_cb.isChecked(),
            use_proxy=self.use_proxy_cb.isChecked(),
            proxy_type=self.proxy_type_combo.currentText().upper(),
            proxy_host=self.proxy_host_edit.text().strip(),
            proxy_port=self.proxy_port_edit.text().strip(),
            proxy_user=self.proxy_user_edit.text().strip(),
            proxy_pass=self.proxy_pass_edit.text(),
            symbol_configs=self._read_extra_rows() if hasattr(self, "extras_table") else [],
        )

    # ---- symbols dropdown loading ----

    def _schedule_symbol_load(self) -> None:
        if self._symbol_load_task and not self._symbol_load_task.done():
            return  # already loading
        self.refresh_symbols_btn.setEnabled(False)
        # In qasync the Qt main thread IS the asyncio loop thread, so we use
        # `create_task` rather than `run_coroutine_threadsafe` (which is for
        # cross-thread submission and triggers a known qasync timer-ID race
        # that crashes the process under load with STATUS_STACK_BUFFER_OVERRUN
        # / `assert timerid not in self.__callbacks`).
        self._symbol_load_task = self.loop.create_task(self._load_symbols_async())

    def _cancel_symbol_load(self) -> None:
        try:
            if self._symbol_load_task:
                self._symbol_load_task.cancel()
        except Exception:
            pass

    async def _load_symbols_async(self) -> None:
        try:
            current = self.symbol_combo.currentText().strip().upper()
            settings = self._read_settings()
            leader = (settings.leader_exchange or "BYBIT").upper()
            self.logger.log(f"symbols: loading MEXC ∩ {leader} list ...")
            symbols = await intersect_symbols(
                proxy_url=settings.proxy_url, leader=leader
            )
            if not symbols:
                self.logger.log("symbols: failed to load (network?). Keeping current value.")
                return
            self.symbol_combo.blockSignals(True)
            self.symbol_combo.clear()
            # Ensure the previously selected symbol stays available even if
            # missing from the fresh intersection (e.g. delisting / network).
            items = list(symbols)
            if current and current not in items:
                items.insert(0, current)
            self.symbol_combo.addItems(items)
            if current and current in items:
                self.symbol_combo.setCurrentText(current)
            elif self.settings.symbol in items:
                self.symbol_combo.setCurrentText(self.settings.symbol)
            elif items:
                self.symbol_combo.setCurrentIndex(0)
            self.symbol_combo.blockSignals(False)
            self.logger.log(f"symbols: loaded {len(symbols)} pairs")
        except Exception as e:
            self.logger.log(f"symbols: error {e!r}")
        finally:
            self.refresh_symbols_btn.setEnabled(True)

    # ---- logger ----

    def _wire_logger(self) -> None:
        for line in self.logger.buffer:
            self.log_view.appendPlainText(line)
        self.logger.subscribe(self._append_log)

    def _append_log(self, line: str) -> None:
        self.log_view.appendPlainText(line)
        self.log_view.moveCursor(QTextCursor.MoveOperation.End)

    # ---- actions ----

    def _on_save(self) -> None:
        s = self._read_settings()
        try:
            s.save()
            self.logger.log("settings saved (UID is not persisted to disk)")
        except Exception as e:
            QMessageBox.critical(self, "Error", f"Failed to save settings: {e}")

    def _on_connect(self) -> None:
        """Test every UID by issuing one signed account_asset call per account.

        Aggregates results: shows N OK / M failed; balance cell sums equity
        across all OK accounts.
        """
        s = self._read_settings()
        if not s.uids:
            self.connect_status.setText("✗ заполни UID")
            self.connect_status.setStyleSheet("color: #ff6464;")
            return

        self.connect_btn.setEnabled(False)
        self.connect_status.setText(
            f"⏳ подключение ({len(s.uids)} аккаунт{'ов' if len(s.uids) != 1 else ''})..."
        )
        self.connect_status.setStyleSheet("color: #ffb04a;")

        async def _check_one(idx: int, uid: str) -> tuple[int, str, float | None, float | None]:
            client = MexcWebClient(uid=uid, proxy=s.proxy_url)
            try:
                asset = await client.account_asset("USDT")
                return idx, "OK", asset.available, asset.equity
            except Exception as e:  # noqa: BLE001
                return idx, str(e), None, None

        async def _do_connect() -> None:
            results = await asyncio.gather(
                *(_check_one(i, u) for i, u in enumerate(s.uids))
            )
            total_eq = 0.0
            total_av = 0.0
            ok_count = 0
            errors: list[str] = []
            for idx, msg, av, eq in results:
                if msg == "OK" and av is not None and eq is not None:
                    ok_count += 1
                    total_eq += eq
                    total_av += av
                    self.logger.log(
                        f"OK MEXC[{idx}] connect test: equity={eq:.4f} avail={av:.4f}"
                    )
                else:
                    errors.append(f"[{idx}] {msg[:120]}")
                    self.logger.log(f"ERR MEXC[{idx}] connect test failed: {msg[:200]}")
            self._connect_done_multi(
                ok_count=ok_count,
                total=len(s.uids),
                errors=errors,
                total_equity=total_eq if ok_count else None,
                total_available=total_av if ok_count else None,
            )

        # Use create_task on the qasync loop directly — see comment in
        # _schedule_symbol_load().  run_coroutine_threadsafe from the main Qt
        # thread races qasync's internal QTimer bookkeeping and aborts the
        # process on the very first connect attempt.
        self.loop.create_task(_do_connect())

    def _connect_done_multi(
        self,
        *,
        ok_count: int,
        total: int,
        errors: list[str],
        total_equity: float | None,
        total_available: float | None,
    ) -> None:
        def apply() -> None:
            self.connect_btn.setEnabled(True)
            if ok_count == total and total > 0:
                self.connect_status.setText(
                    f"✓ {ok_count}/{total} OK · "
                    f"equity={total_equity or 0.0:.4f} USDT"
                )
                self.connect_status.setStyleSheet("color: #2ecc71;")
                self.connect_status.setToolTip("")
            elif ok_count > 0:
                self.connect_status.setText(
                    f"⚠ {ok_count}/{total} OK · {len(errors)} ошибок"
                )
                self.connect_status.setStyleSheet("color: #ffb04a;")
                self.connect_status.setToolTip("\n".join(errors))
            else:
                self.connect_status.setText(f"✗ 0/{total} — все упали")
                self.connect_status.setStyleSheet("color: #ff6464;")
                self.connect_status.setToolTip("\n".join(errors))
            if total_equity is not None and total_available is not None:
                label_prefix = "Σ " if total > 1 else ""
                self.st_balance.setTextFormat(Qt.TextFormat.RichText)
                self.st_balance.setText(
                    f"<span style='font-size:12pt;font-weight:600;color:#2ecc71'>"
                    f"{label_prefix}{total_equity:.4f}</span>"
                    f"<br><span style='font-size:9pt;color:#909090'>"
                    f"avail {total_available:.4f}</span>"
                )
        apply()

    def _on_cancel_all(self) -> None:
        """Manual 'cancel all open limits across all accounts' button.

        Works in any state (engine running or not).  Spawns ad-hoc
        MexcWebClients from current form UIDs / proxy and lists/cancels
        every open order on every account, ignoring symbol.  Result is
        logged.
        """
        s = self._read_settings()
        if not s.uids:
            self.logger.log("cancel-all: no UIDs entered, nothing to do")
            return
        self.cancel_all_btn.setEnabled(False)

        async def _do() -> None:
            total = 0
            try:
                clients = [MexcWebClient(uid=u, proxy=s.proxy_url) for u in s.uids]
                for idx, c in enumerate(clients):
                    try:
                        items = await c.open_orders(None)
                    except Exception as e:  # noqa: BLE001
                        self.logger.log(
                            f"cancel-all MEXC[{idx}]: open_orders failed: {e!r}"
                        )
                        continue
                    ids: list[int] = []
                    for it in items or []:
                        try:
                            oid = int(it.get("orderId") or it.get("id") or 0)
                        except (TypeError, ValueError):
                            continue
                        if oid:
                            ids.append(oid)
                    if not ids:
                        self.logger.log(
                            f"cancel-all MEXC[{idx}]: nothing to cancel"
                        )
                        continue
                    try:
                        resp = await c.cancel_orders(ids)
                        ok = bool((resp or {}).get("success"))
                        self.logger.log(
                            f"cancel-all MEXC[{idx}]: cancelled {len(ids)} "
                            f"LIMIT(s) ok={ok}"
                        )
                        total += len(ids)
                    except Exception as e:  # noqa: BLE001
                        self.logger.log(
                            f"cancel-all MEXC[{idx}]: cancel_orders failed: {e!r}"
                        )
                self.logger.log(
                    f"cancel-all: done — {total} order(s) cancelled across "
                    f"{len(clients)} account(s)"
                )
            finally:
                self.cancel_all_btn.setEnabled(True)

        self.loop.create_task(_do())

    def _on_start(self) -> None:
        s = self._read_settings()
        if not s.paper_mode and not s.uids:
            QMessageBox.warning(
                self,
                "UID required",
                "Real trading requires at least one UID (u_id cookie value from mexc.com session).\n"
                "Either fill UID(s), or enable Paper mode for a dry run.",
            )
            return

        # Sanity-check duplicate / blank symbols in extras.
        all_settings = s.iter_engine_settings()
        seen_symbols: set[str] = set()
        deduped: list = []
        for sub in all_settings:
            sym = (sub.symbol or "").strip().upper()
            if not sym or sym in seen_symbols:
                continue
            seen_symbols.add(sym)
            deduped.append(sub)
        if not deduped:
            QMessageBox.warning(
                self,
                "No symbol",
                "Не задана ни одна монета.  Заполни Symbol для основной монеты или "
                "включи хотя бы одну строку в таблице дополнительных монет.",
            )
            return

        self.settings = s
        self.engines = []
        self._engine_statuses = {}

        for sub in deduped:
            tag = sub.symbol
            sub_logger = self.logger.tagged(tag) if len(deduped) > 1 else self.logger
            clients: list[MexcWebClient] = [
                MexcWebClient(uid=u, proxy=sub.proxy_url) for u in sub.uids
            ]
            eng = StrategyEngine(
                settings=sub,
                logger=sub_logger,
                clients=clients,
            )
            # Capture the symbol in the lambda's default arg to avoid late-binding.
            eng.set_status_callback(
                lambda st, _sym=tag: self._on_engine_status(_sym, st)
            )
            self.engines.append(eng)

        # Backward-compat alias for paths that touch self.engine directly
        # (the license heartbeat's on_revoke callback, etc.).
        self.engine = self.engines[0] if self.engines else None

        self._set_form_enabled(False)
        self.start_btn.setEnabled(False)
        self.stop_btn.setEnabled(True)

        n = len(self.engines)
        symbols = [e.settings.symbol for e in self.engines]
        self._seed_per_symbol_panel(symbols)
        if n > 1:
            self.logger.log(
                f"=== MULTI-SYMBOL: starting {n} engines for {', '.join(symbols)} ==="
            )

        for eng in self.engines:
            self.loop.create_task(eng.start())

    def _seed_per_symbol_panel(self, symbols: list[str]) -> None:
        """Populate the per-symbol breakdown table with one row per active
        symbol.  Called from `_on_start` after engines are built."""
        self.per_symbol_table.setRowCount(0)
        self._per_symbol_row: dict[str, int] = {}
        if len(symbols) <= 1:
            self.per_symbol_box.setVisible(False)
            return
        self.per_symbol_box.setVisible(True)
        for sym in symbols:
            r = self.per_symbol_table.rowCount()
            self.per_symbol_table.insertRow(r)
            self._per_symbol_row[sym] = r
            for c, text in enumerate((sym, "—", "—", "—", "0", "+0.0000 USDT", "—")):
                item = QTableWidgetItem(text)
                if c == 0:
                    f = item.font()
                    f.setBold(True)
                    item.setFont(f)
                self.per_symbol_table.setItem(r, c, item)

    def _clear_per_symbol_panel(self) -> None:
        self.per_symbol_table.setRowCount(0)
        self._per_symbol_row = {}
        self.per_symbol_box.setVisible(False)

    def _render_per_symbol_status(self, payload: tuple[str, EngineStatus]) -> None:
        symbol, st = payload
        r = getattr(self, "_per_symbol_row", {}).get(symbol)
        if r is None:
            return
        # Leader cell
        leader_cell = self.per_symbol_table.item(r, 1)
        if leader_cell is None:
            return
        if not st.leader_connected:
            leader_cell.setText(f"❌ {st.leader_name}")
        elif not st.leader_fresh:
            leader_cell.setText(f"⚠ {st.leader_name} stale")
        else:
            leader_cell.setText(f"✓ {st.leader_name} {st.leader_mid:.6f}")
        # MEXC cell
        mexc_cell = self.per_symbol_table.item(r, 2)
        if not st.mexc_connected:
            mexc_cell.setText("❌ MEXC")
        elif not st.mexc_fresh:
            mexc_cell.setText(f"⚠ stale {st.mexc_mid:.6f}")
        else:
            mexc_cell.setText(f"✓ {st.mexc_mid:.6f}")
        # Gap cell
        gap_cell = self.per_symbol_table.item(r, 3)
        if st.entry_ticks > 0:
            best_tick = max(st.long_gap_ticks, st.short_gap_ticks)
            side_hint = "L" if st.long_gap_ticks >= st.short_gap_ticks else "S"
            gap_cell.setText(f"{side_hint} {best_tick:+.1f}t / {st.entry_ticks}t")
        else:
            gap_cell.setText(f"{st.gap_pct:+.4f}% / ±{st.entry_pct:.4f}%")
        # Trades
        self.per_symbol_table.item(r, 4).setText(str(st.trades_count))
        # PnL
        pnl_cell = self.per_symbol_table.item(r, 5)
        pnl_cell.setText(f"{st.realized_pnl:+.4f} USDT")
        # Position
        pos_cell = self.per_symbol_table.item(r, 6)
        if st.position_side:
            pos_cell.setText(f"{st.position_side} ({st.position_pnl:+.4f})")
        else:
            pos_cell.setText("—")

    def _on_engine_status(self, symbol: str, st: EngineStatus) -> None:
        """Per-engine status callback used by multi-symbol mode.

        Stores the latest status per symbol, then routes the PRIMARY
        symbol's status to the existing status-panel renderer with
        aggregate counters (trades / realized PnL summed across all
        symbols) so the top bar always shows the bot-wide totals.

        Also routes per-symbol breakdown to `_per_symbol_bridge` so the
        sub-panel can show each coin's individual connection state.
        """
        self._engine_statuses[symbol] = st
        primary_symbol = self.engines[0].settings.symbol if self.engines else symbol
        primary = self._engine_statuses.get(primary_symbol, st)
        if len(self._engine_statuses) > 1:
            # Aggregate counters across all engines.
            from dataclasses import replace as _dc_replace
            total_trades = sum(s2.trades_count for s2 in self._engine_statuses.values())
            total_pnl = sum(s2.realized_pnl for s2 in self._engine_statuses.values())
            primary = _dc_replace(
                primary,
                trades_count=total_trades,
                realized_pnl=total_pnl,
            )
        self._status_bridge.status.emit(primary)
        # Per-symbol breakdown: emit on a dedicated signal so the GUI
        # thread refreshes the breakdown table without race-conditions.
        self._per_symbol_bridge.status.emit((symbol, st))

    def _on_stop(self) -> None:
        if not self.engines:
            return
        engs = list(self.engines)

        async def _shutdown() -> None:
            for eng in engs:
                try:
                    await eng.stop()
                except Exception as e:
                    self.logger.log(f"stop error ({eng.settings.symbol}): {e!r}")

        self.loop.create_task(_shutdown())
        self.engines = []
        self.engine = None
        self._engine_statuses = {}
        self._clear_per_symbol_panel()
        self.stop_btn.setEnabled(False)
        self.start_btn.setEnabled(True)
        self._set_form_enabled(True)

    def _update_proxy_inputs_enabled(self, on: bool) -> None:
        for w in (
            self.proxy_type_combo, self.proxy_host_edit, self.proxy_port_edit,
            self.proxy_user_edit, self.proxy_pass_edit,
        ):
            w.setEnabled(on)

    def _set_form_enabled(self, enabled: bool) -> None:
        for w in (
            self.uids_edit, self.leader_combo, self.symbol_combo,
            self.volume_min_spin, self.volume_max_spin, self.leverage_spin,
            self.entry_ticks_spin, self.entry_pct_spin,
            self.exit_revert_spin, self.convergence_exit_spin,
            self.max_gap_spin, self.sl_spin,
            self.cooldown_spin, self.max_loss_spin, self.max_trades_spin,
            self.order_type_combo, self.close_order_type_combo, self.slippage_spin,
            self.max_signal_age_spin, self.max_mexc_drift_spin,
            self.entry_edge_spin, self.entry_cancel_spin, self.post_fill_check_spin,
            self.open_type_combo, self.paper_mode_cb,
            self.use_proxy_cb, self.proxy_type_combo,
            self.proxy_host_edit, self.proxy_port_edit,
            self.proxy_user_edit, self.proxy_pass_edit,
            self.refresh_symbols_btn,
        ):
            w.setEnabled(enabled)
        if enabled:
            self._update_proxy_inputs_enabled(self.use_proxy_cb.isChecked())
