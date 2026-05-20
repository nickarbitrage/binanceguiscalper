"""License activation dialog — shown at startup if no valid local cache.

Modal Qt dialog: user types an activation code, we POST to the Worker,
on success the main window is allowed to open.  Also supports an
"Unban device" tab for users whose hardware got banned.
"""
from __future__ import annotations

import asyncio

from PyQt6.QtWidgets import (
    QApplication,
    QDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from rascor.license.client import LicenseError, activate, unban, verify_or_load


class LicenseDialog(QDialog):
    """Modal dialog. On accept(), self.state contains the verified LicenseState."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("rascor — Активация")
        self.setModal(True)
        self.resize(520, 240)
        self.state = None  # type: ignore[assignment]

        layout = QVBoxLayout(self)
        self.tabs = QTabWidget()
        layout.addWidget(self.tabs)
        self.tabs.addTab(self._build_activate_tab(),
                         "Активировать код")
        self.tabs.addTab(self._build_unban_tab(),
                         "Разбанить устройство")

    # ---- activate tab ---------------------------------------------------

    def _build_activate_tab(self) -> QWidget:
        w = QWidget()
        v = QVBoxLayout(w)
        v.addWidget(QLabel(
            "Введи код активации.  Формат:  D-XXXX-XXXX-XXXX-XXXX-XXXX  "
            "(D=24h, L=lifetime)."
        ))
        self.code_input = QLineEdit()
        self.code_input.setPlaceholderText("D-XXXX-XXXX-XXXX-XXXX-XXXX")
        self.code_input.textChanged.connect(self._normalize_code)
        v.addWidget(self.code_input)

        self.status_label = QLabel("")
        self.status_label.setWordWrap(True)
        v.addWidget(self.status_label)

        row = QHBoxLayout()
        self.activate_btn = QPushButton("Активировать")
        self.activate_btn.clicked.connect(self._on_activate)
        row.addWidget(self.activate_btn)
        self.cancel_btn = QPushButton("Отмена")
        self.cancel_btn.clicked.connect(self.reject)
        row.addWidget(self.cancel_btn)
        v.addLayout(row)
        v.addStretch(1)
        return w

    # ---- unban tab -------------------------------------------------------

    def _build_unban_tab(self) -> QWidget:
        w = QWidget()
        v = QVBoxLayout(w)
        v.addWidget(QLabel(
            "Если устройство было забанено (например, попытка использовать "
            "код на другом железе) — введи свой основной код и unban-код.  "
            "Unban-код одноразовый."
        ))
        self.unban_main_code = QLineEdit()
        self.unban_main_code.setPlaceholderText(
            "Основной код:  D-XXXX-XXXX-XXXX-XXXX-XXXX"
        )
        self.unban_main_code.textChanged.connect(
            lambda: self._normalize_widget(self.unban_main_code)
        )
        v.addWidget(self.unban_main_code)

        self.unban_code_input = QLineEdit()
        self.unban_code_input.setPlaceholderText(
            "Unban-код: U-XXXX-XXXX-XXXX-XXXX-XXXX"
        )
        self.unban_code_input.textChanged.connect(
            lambda: self._normalize_widget(self.unban_code_input)
        )
        v.addWidget(self.unban_code_input)

        self.unban_status_label = QLabel("")
        self.unban_status_label.setWordWrap(True)
        v.addWidget(self.unban_status_label)

        row = QHBoxLayout()
        self.unban_btn = QPushButton("Разбанить + Активировать заново")
        self.unban_btn.clicked.connect(self._on_unban)
        row.addWidget(self.unban_btn)
        v.addLayout(row)
        v.addStretch(1)
        return w

    # ---- helpers ---------------------------------------------------------

    def _normalize_widget(self, w: QLineEdit) -> None:
        cur = w.text()
        norm = cur.upper().replace(" ", "")
        if norm != cur:
            w.blockSignals(True)
            w.setText(norm)
            w.blockSignals(False)

    def _normalize_code(self) -> None:
        self._normalize_widget(self.code_input)

    def _set_status(self, label: QLabel, msg: str, *, ok: bool = False) -> None:
        color = "#2a8" if ok else "#b22"
        label.setText(f"<span style='color:{color}'>{msg}</span>")

    # ---- async glue ------------------------------------------------------

    def _run_async(self, coro):
        """Run a coroutine to completion on a private one-shot loop.

        The dialog is intentionally shown BEFORE qasync's main loop is
        attached, so we are free to create our own short-lived event
        loop here.  Each call gets a fresh loop to avoid leaking state.
        """
        loop = asyncio.new_event_loop()
        try:
            return loop.run_until_complete(coro)
        finally:
            try:
                loop.close()
            except Exception:
                pass

    # ---- callbacks -------------------------------------------------------

    def _on_activate(self) -> None:
        code = self.code_input.text().strip()
        if not code:
            self._set_status(self.status_label, "Введи код")
            return
        self.activate_btn.setEnabled(False)
        self.cancel_btn.setEnabled(False)
        self._set_status(self.status_label, "Активация...", ok=True)
        QApplication.processEvents()
        try:
            self.state = self._run_async(activate(code))
            self._set_status(self.status_label, "OK", ok=True)
            self.accept()
        except LicenseError as e:
            self._set_status(self.status_label, str(e))
        except Exception as e:  # noqa: BLE001
            self._set_status(self.status_label,
                             f"Сетевая ошибка: {e!r}")
        finally:
            self.activate_btn.setEnabled(True)
            self.cancel_btn.setEnabled(True)

    def _on_unban(self) -> None:
        main_code = self.unban_main_code.text().strip()
        u_code = self.unban_code_input.text().strip()
        if not main_code or not u_code:
            self._set_status(self.unban_status_label, "Заполни оба поля")
            return
        self.unban_btn.setEnabled(False)
        self._set_status(self.unban_status_label, "Снимаем бан...", ok=True)
        QApplication.processEvents()
        try:
            self._run_async(unban(u_code, main_code))
            self._set_status(
                self.unban_status_label,
                "Бан снят. Теперь активируй основной код на вкладке слева.",
                ok=True,
            )
            self.code_input.setText(main_code)
            self.tabs.setCurrentIndex(0)
        except LicenseError as e:
            self._set_status(self.unban_status_label, str(e))
        except Exception as e:  # noqa: BLE001
            self._set_status(self.unban_status_label,
                             f"Сетевая ошибка: {e!r}")
        finally:
            self.unban_btn.setEnabled(True)


def verify_license_blocking() -> object | None:
    """Synchronous entrypoint called from main().

    Returns a LicenseState if verification succeeded (cache or activation),
    or None if the user cancelled.  Raises nothing — caller decides what
    to do.
    """
    # Try cache + heartbeat first; if that works no dialog needed.
    try:
        state = _try_cached()
        if state is not None:
            return state
    except LicenseError as e:
        # Show error in dialog as well.
        QMessageBox.warning(None, "Лицензия", str(e))

    dlg = LicenseDialog()
    if dlg.exec() == QDialog.DialogCode.Accepted:
        return dlg.state
    return None


def _try_cached() -> object | None:
    """Try to silently verify using the existing local cache.

    Returns LicenseState on success, None if no cache exists.  Re-raises
    LicenseError on hard failures (revoked / expired / etc.)."""
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(verify_or_load(None))
    except LicenseError as e:
        if str(e) == "no_cached_license":
            return None
        raise
    finally:
        try:
            loop.close()
        except Exception:
            pass
