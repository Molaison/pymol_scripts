"""Token-driven visual hierarchy and shared chrome widgets for PymolPlugins Qt UIs."""

from __future__ import annotations

from pathlib import Path
import sys
from typing import Optional

from pymol.Qt import QtCore, QtGui, QtWidgets

from .tokens import (
    FONT_SIZE_MAC_PX,
    FONT_SIZE_PT,
    HIT_TARGET,
    LIGHT_THEME,
    RADIUS,
    SPACING,
    ThemeTokens,
    get_theme,
    is_dark_palette,
)


def _dark_palette() -> bool:
    return is_dark_palette()


def scrollbar_style(dark: Optional[bool] = None) -> str:
    """Return theme-aware thin scrollbar stylesheet."""
    t = get_theme(dark)
    return f"""
QScrollBar {{ background: transparent; margin: 0; border: 0; }}
QScrollBar:vertical, QTableView QScrollBar:vertical, QTreeWidget QScrollBar:vertical,
QScrollArea QScrollBar:vertical {{ width: 6px; }}
QScrollBar:horizontal, QTableView QScrollBar:horizontal, QTreeWidget QScrollBar:horizontal,
QScrollArea QScrollBar:horizontal {{ height: 6px; }}
QScrollBar::handle {{ background: {t.scrollbar_thumb}; border-radius: {RADIUS['sm']}px; }}
QScrollBar::handle:vertical {{ min-height: 24px; }}
QScrollBar::handle:horizontal {{ min-width: 24px; }}
QScrollBar::handle:hover, QScrollBar::handle:pressed {{ background: {t.scrollbar_thumb_hover}; }}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{ height: 0; }}
QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal {{ width: 0; }}
QScrollBar::add-page, QScrollBar::sub-page {{ background: transparent; }}
"""


def _render_workspace_qss(t: ThemeTokens, dropdown_icon: str, dropdown_disabled_icon: str) -> str:
    r_sm, r_md, r_lg, r_pill = RADIUS["sm"], RADIUS["md"], RADIUS["lg"], RADIUS["pill"]
    f_cap = FONT_SIZE_PT["caption"]
    f_body = FONT_SIZE_PT["body"]
    f_sec = FONT_SIZE_PT["section"]
    f_met = FONT_SIZE_PT["metric"]
    f_title = FONT_SIZE_PT["title"]
    icon_sz = HIT_TARGET["icon_button"]
    ctrl_h = HIT_TARGET["control_min_height"]
    return f"""
QWidget {{ font-family: 'Segoe UI'; font-size: {f_body}pt; color: {t.text_primary}; }}
QDialog, QWidget[workspace='true'], QWidget#annotationWorkspace, QWidget#batchWorkspace,
QWidget#collectionsWorkspace, QWidget#showPresets, QWidget#compareStructures {{
    background: {t.surface_canvas};
}}
QLabel {{ background: transparent; }}
QLabel[role='muted'] {{ color: {t.text_muted}; font-size: {f_cap}pt; }}
QLabel#datasetTitle {{ font-size: {f_sec}pt; font-weight: 600; }}
QLabel#currentTitle {{ font-size: {f_title}pt; font-weight: 600; }}
QLabel#selectionCount {{ color: {t.text_accent}; font-size: {f_body}pt; }}
QLabel[role='scoreValue'] {{ font-size: {f_met}pt; font-weight: 600; }}
QLabel[role='scoreRelative'] {{ color: {t.text_secondary}; }}
QLabel[role='scoreBadge'], QLabel[role='reviewBadge'] {{ padding: 2px 6px; border-radius: {r_md}px; }}
QLabel[role='scopeBadge'] {{
    padding: 2px 8px; border-radius: {r_pill}px; font-size: {f_cap}pt; font-weight: 600;
}}
QLabel[role='scopeBadge'][tone='object'] {{ background: {t.scope_object_bg}; color: {t.scope_object_fg}; }}
QLabel[role='scopeBadge'][tone='multi'] {{ background: {t.scope_multi_bg}; color: {t.scope_multi_fg}; }}
QLabel[role='scopeBadge'][tone='scene'] {{ background: {t.scope_scene_bg}; color: {t.scope_scene_fg}; }}
QLabel[tone='good'] {{ background: {t.status_good_bg}; color: {t.status_good_fg}; }}
QLabel[tone='bad'] {{ background: {t.status_bad_bg}; color: {t.status_bad_fg}; }}
QLabel[tone='middle'], QPushButton[role='laterToggle']:checked:enabled {{
    background: {t.status_warn_bg}; color: {t.status_warn_fg};
}}
QLabel[tone='neutral'] {{ background: {t.status_neutral_bg}; color: {t.status_neutral_fg}; }}
QFrame#candidateCard {{ background: {t.surface_subtle}; border: 0; border-radius: {r_md}px; }}
QFrame#reviewCard, QFrame#sourceCard {{ background: {t.surface_canvas}; border: 0; }}
QPushButton, QToolButton {{
    background: {t.surface_control}; border: 1px solid {t.border_default}; border-radius: {r_md}px;
    padding: 6px 11px; min-height: 20px; color: {t.text_primary};
}}
QPushButton[role='compact'], QToolButton[role='compact'], QPushButton[role='laterToggle'] {{ padding: 4px 8px; }}
QPushButton#position {{
    background: transparent; border-color: transparent; color: {t.text_accent};
    font-size: {f_cap}pt; text-decoration: underline; padding: 2px 5px;
}}
QPushButton#position:hover {{ background: {t.surface_hover_quiet}; }}
QPushButton#position:focus {{ border-color: {t.accent_focus}; }}
QPushButton:hover, QToolButton:hover {{ background: {t.surface_control_hover}; border-color: {t.border_hover}; }}
QPushButton:focus, QToolButton:focus {{ border-color: {t.accent_focus}; }}
QPushButton[role='quiet']:focus, QToolButton[role='quiet']:focus,
QToolButton[role='view']:focus {{ border-color: {t.accent_focus}; }}
QPushButton[role='primary']:focus {{ border: 2px solid {t.accent_focus_primary}; }}
QPushButton:disabled, QToolButton:disabled {{
    color: {t.text_disabled}; background: {t.surface_control_disabled}; border-color: {t.border_disabled};
}}
QPushButton[role='primary'] {{
    background: {t.accent_primary}; border-color: {t.accent_primary};
    color: {t.text_on_accent}; font-weight: 600; padding: 9px 20px;
}}
QPushButton[role='primary']:hover {{ background: {t.accent_hover}; border-color: {t.accent_hover}; }}
QPushButton[role='primary']:disabled {{
    background: {t.accent_disabled_bg}; border-color: {t.accent_disabled_bg}; color: {t.text_on_accent_disabled};
}}
QPushButton[role='danger'] {{
    background: {t.danger_bg}; border-color: {t.danger_border}; color: {t.danger_fg}; font-weight: 500;
}}
QPushButton[role='danger']:hover {{ background: {t.danger_hover_bg}; border-color: {t.danger_fg}; }}
QPushButton[role='danger']:focus {{ border: 2px solid {t.danger_fg}; }}
QPushButton[role='choice'] {{
    padding: 9px 12px; border: 2px solid {t.border_default}; min-width: 42px; font-weight: 500;
}}
QPushButton[role='choice']:checked {{
    background: {t.surface_selected}; border-color: {t.accent_primary}; color: {t.text_accent};
}}
QWidget#annotationForm QPushButton[role='choice'] {{ padding: 5px 9px; }}
QWidget#annotationForm QPushButton[role='primary'] {{ padding: 5px 7px; }}
QPushButton[role='quiet'], QToolButton[role='quiet'] {{
    background: transparent; border-color: transparent; color: {t.text_quiet};
}}
QPushButton[role='quiet']:hover, QToolButton[role='quiet']:hover {{
    background: {t.surface_hover_quiet}; color: {t.text_accent_hover};
}}
QToolButton[role='view'] {{ background: transparent; border-color: transparent; color: {t.text_view}; }}
QToolButton[role='view']:hover {{ background: {t.surface_hover_view}; }}
QToolButton[role='view']:checked {{
    background: {t.surface_selected}; border-color: {t.border_selected}; color: {t.text_accent};
}}
QToolButton[role='view']:disabled {{ color: {t.text_disabled}; }}
QToolButton[popupMode='1'], QToolButton[popupMode='2'] {{ padding-right: 28px; }}
QWidget#annotationForm QToolButton[role='compact'] {{ padding: 4px 20px 4px 6px; }}
QToolButton[role='icon'] {{
    background: transparent; border: 0; padding: 0;
    min-width: {icon_sz}px; max-width: {icon_sz}px; min-height: {icon_sz}px; max-height: {icon_sz}px;
}}
QToolButton[role='icon']:hover {{ background: {t.surface_hover_icon}; }}
QToolButton[role='icon']:focus {{ border: 2px solid {t.accent_focus}; border-radius: {r_md}px; }}
QComboBox {{
    min-height: {ctrl_h}px; padding: 0 27px 0 7px;
    background: {t.surface_control}; border: 1px solid {t.border_default}; border-radius: {r_md}px;
    color: {t.text_primary};
}}
QComboBox:focus {{ border-color: {t.accent_focus}; }}
QComboBox:disabled {{ background: {t.surface_input_disabled}; color: {t.text_disabled}; }}
QComboBox::drop-down {{
    subcontrol-origin: padding; subcontrol-position: top right;
    width: 26px; border: 0; background: transparent;
}}
QToolButton::menu-button {{ background: transparent; border: 0; width: 24px; }}
QToolButton::menu-indicator, QPushButton::menu-indicator {{
    subcontrol-origin: padding; subcontrol-position: center right; right: 3px;
}}
QComboBox::down-arrow, QToolButton::menu-arrow,
QToolButton::menu-indicator, QPushButton::menu-indicator {{
    width: 16px; height: 16px; image: url("{dropdown_icon}");
}}
QComboBox::down-arrow:disabled, QToolButton::menu-arrow:disabled,
QToolButton::menu-indicator:disabled, QPushButton::menu-indicator:disabled {{
    image: url("{dropdown_disabled_icon}");
}}
QToolButton[role='icon']::menu-indicator {{ image: none; width: 0; height: 0; }}
QPushButton[role='segment'] {{ padding: 8px 16px; }}
QPushButton[role='segment']:checked {{
    background: {t.surface_selected}; border-color: {t.border_selected}; color: {t.text_accent};
}}
QPushButton[role='compactSegment'] {{
    padding: 3px 10px; min-height: {HIT_TARGET['compact_min_height']}px;
    font-size: {f_cap}pt; background: {t.surface_subtle};
    border: 1px solid {t.border_default}; color: {t.text_secondary};
}}
QPushButton[role='compactSegment']:hover {{
    background: {t.surface_control_hover}; border-color: {t.border_hover}; color: {t.text_primary};
}}
QPushButton[role='compactSegment']:checked {{
    background: {t.surface_selected}; border-color: {t.accent_primary};
    color: {t.text_accent}; font-weight: 600;
}}
QPushButton[role='chip'] {{
    padding: 4px 8px; min-height: {HIT_TARGET['compact_min_height']}px;
    border: 1px solid {t.border_default}; border-radius: {r_md}px;
    background: {t.surface_control}; color: {t.text_primary};
    font-size: {f_cap}pt; font-weight: 500;
}}
QPushButton[role='chip']:hover {{
    background: {t.surface_control_hover}; border-color: {t.border_hover};
}}
QPushButton[role='chip']:checked {{
    background: {t.surface_selected}; border-color: {t.accent_primary};
    color: {t.text_accent}; font-weight: 600;
}}
QPushButton[role='chip'][active='true'] {{
    background: {t.surface_selected}; border-color: {t.border_selected};
    color: {t.text_accent};
}}
QPushButton[role='chip'][tone='accent'] {{
    border-color: {t.border_selected}; color: {t.text_accent};
}}
QPushButton[role='chip'][tone='danger'] {{
    background: {t.danger_bg}; border-color: {t.danger_border}; color: {t.danger_fg};
}}
QPushButton[role='chip'][tone='danger']:hover {{
    background: {t.danger_hover_bg}; border-color: {t.danger_fg};
}}
QPushButton[role='chip'][tone='danger']:checked {{
    background: {t.danger_hover_bg}; border-color: {t.danger_fg}; color: {t.danger_fg}; font-weight: 600;
}}
QWidget#contigBoard, QWidget#contigTracks, QScrollArea#contigScroll {{
    background: {t.surface_canvas}; border: 0;
}}
QWidget#contigBoard QPushButton {{
    font-size: {f_cap}pt; min-height: {HIT_TARGET['compact_min_height']}px;
    padding: 3px 4px; font-weight: normal;
}}
QWidget#contigBoard QSpinBox, QWidget#contigBoard QComboBox {{
    font-size: {f_cap}pt; min-height: {ctrl_h}px;
}}
QWidget#contigBoard QSpinBox {{ padding: 0 3px; }}
QWidget#contigBoard QComboBox {{ padding: 0 0 0 4px; }}
QWidget#contigBoard QLabel[role='contextTitle'] {{
    color: {t.text_primary}; font-weight: 600;
}}
QWidget#contigBoard QPushButton[track='fixed']:checked {{
    background: {t.contig_fixed}; border-color: {t.contig_fixed}; color: {t.surface_canvas};
}}
QWidget#contigBoard QPushButton[track='backbone']:checked {{
    background: {t.contig_backbone}; border-color: {t.contig_backbone}; color: {t.surface_canvas};
}}
QWidget#contigBoard QPushButton[track='keep_seq']:checked {{
    background: {t.contig_keep_seq}; border-color: {t.contig_keep_seq}; color: {t.surface_canvas};
}}
QWidget#contigBoard QPushButton[track='free']:checked {{
    border: 1px dashed {t.contig_free}; color: {t.text_primary}; background: {t.surface_subtle};
}}
QWidget#contigBoard QPushButton[track='hotspot']:checked {{
    background: {t.contig_hotspot}; border-color: {t.contig_hotspot}; color: {t.surface_canvas};
}}
QWidget#contigBoard QPushButton[partial='true'] {{
    border: 1px dashed {t.text_muted}; background: {t.surface_control};
}}
QWidget#contigBoard QPushButton[track='hotspot'][partial='true'] {{
    color: {t.contig_hotspot}; border-color: {t.contig_hotspot};
}}
QToolButton[role='sectionToggle'] {{
    background: transparent; border: 0; border-top: 1px solid {t.border_subtle};
    border-radius: 0; padding: 6px 2px 3px 2px; min-height: 22px;
    color: {t.text_secondary}; font-size: {f_cap}pt; font-weight: 600;
    text-align: left;
}}
QToolButton[role='sectionToggle']:hover {{
    background: {t.surface_hover_quiet}; color: {t.text_primary};
}}
QFrame#inlineDrawer {{
    background: {t.surface_subtle}; border: 1px solid {t.border_subtle};
    border-radius: {r_md}px;
}}
QFrame#readOnlyNotice {{
    background: {t.status_warn_bg}; border: 1px solid {t.border_subtle};
    border-radius: {r_md}px;
}}
QFrame#readOnlyNotice QLabel {{ color: {t.status_warn_fg}; font-size: {f_cap}pt; font-weight: 600; }}
QFrame#targetBanner {{
    background: {t.status_warn_bg}; border: 1px solid {t.status_warn_fg};
    border-radius: {r_md}px;
}}
QFrame#targetBanner QLabel {{ color: {t.status_warn_fg}; font-size: {f_cap}pt; font-weight: 600; }}
QFrame#targetBanner QPushButton[role='compact'] {{
    padding: 2px 8px; min-height: {HIT_TARGET['compact_min_height']}px;
    font-size: {f_cap}pt; font-weight: 600;
    background: {t.surface_canvas}; border: 1px solid {t.status_warn_fg};
    color: {t.status_warn_fg};
}}
QFrame#targetBanner QPushButton[role='compact']:hover {{
    background: {t.surface_control_hover};
}}
QLabel[role='scopeBadge'] {{
    padding: 2px 8px; border-radius: {r_sm}px; font-size: {f_cap}pt; font-weight: 600;
    background: {t.status_neutral_bg}; color: {t.status_neutral_fg};
}}
QLabel[role='scopeBadge'][tone='good'] {{ background: {t.status_good_bg}; color: {t.status_good_fg}; }}
QLabel[role='scopeBadge'][tone='warn'] {{ background: {t.status_warn_bg}; color: {t.status_warn_fg}; }}
QLabel[role='scopeBadge'][tone='info'] {{ background: {t.surface_selected}; color: {t.text_accent}; }}
QLineEdit, QPlainTextEdit {{
    background: {t.surface_control}; border: 1px solid {t.border_default}; border-radius: {r_md}px;
    padding: 6px 8px; color: {t.text_primary};
    selection-background-color: {t.surface_selection_bg}; selection-color: {t.text_selection_fg};
}}
QLineEdit:focus, QPlainTextEdit:focus {{ border-color: {t.accent_focus_input}; }}
QLineEdit:disabled, QPlainTextEdit:disabled {{ background: {t.surface_input_disabled}; color: {t.text_disabled}; }}
QLineEdit[invalid='true'], QPlainTextEdit[invalid='true'], QComboBox[invalid='true'] {{
    border-color: {t.status_error_fg}; background: {t.status_error_bg};
}}
QFrame#activeModeChipBar {{
    background: transparent; border: 0;
}}
QPushButton[role='modeChip'] {{
    min-height: 20px; padding: 1px 8px; border-radius: {r_sm}px;
    font-size: {f_cap}pt; font-weight: 600;
    background: {t.surface_selected}; color: {t.text_accent}; border: 1px solid {t.border_selected};
}}
QPushButton[role='modeChip'][tone='caution'] {{
    background: {t.status_warn_bg}; color: {t.status_warn_fg}; border-color: {t.status_warn_fg};
}}
QPushButton[role='modeChip'][tone='neutral'] {{
    background: {t.status_neutral_bg}; color: {t.status_neutral_fg}; border-color: {t.border_subtle};
}}
QPushButton[role='modeChip']:hover {{
    background: {t.surface_control_hover};
}}
QPushButton[role='jumpBadge'] {{
    min-height: 22px; padding: 1px 8px; border-radius: {r_sm}px;
    background: {t.surface_subtle}; border: 1px solid {t.border_subtle};
    color: {t.text_primary}; font-weight: 600; font-size: {f_cap}pt;
}}
QPushButton[role='jumpBadge']:hover {{
    background: {t.surface_selected}; border-color: {t.border_selected}; color: {t.text_accent};
}}
QLineEdit[role='jumpInput'] {{
    min-height: 22px; padding: 1px 6px; font-size: {f_cap}pt;
}}
QFrame#contextualBatchBar {{
    background: {t.surface_selected}; border: 1px solid {t.border_selected};
    border-radius: {r_md}px;
}}
QPushButton[role='actionLink'] {{
    min-height: {HIT_TARGET['compact_min_height']}px; padding: 1px 8px;
    background: transparent; border: 1px solid {t.border_selected};
    border-radius: {r_sm}px; color: {t.text_accent}; font-weight: 600; font-size: {f_cap}pt;
}}
QPushButton[role='actionLink']:hover {{
    background: {t.surface_selected};
}}
QDialog#commandPalette {{
    background: {t.surface_canvas};
}}
QLineEdit#commandPaletteSearch {{
    min-height: 32px; font-size: {f_title}pt; padding: 6px 10px;
}}
QListWidget#commandPaletteList {{
    background: {t.surface_control}; border: 1px solid {t.border_subtle}; border-radius: {r_md}px;
}}
QListWidget#commandPaletteList::item {{
    padding: 6px 10px; border-bottom: 1px solid {t.border_row};
}}
QLabel[role='error'], QPlainTextEdit[role='error'] {{
    color: {t.status_error_fg}; background: {t.status_error_bg}; border: 0; padding: 10px; border-radius: {r_lg}px;
}}
QFrame#errorBanner {{ background: {t.status_error_bg}; border-radius: {r_lg}px; }}
QFrame#errorBanner QLabel[role='error'] {{ background: transparent; padding: 0; }}
QPushButton[role='dismissError'] {{
    background: transparent; border-color: transparent; color: {t.status_error_fg}; padding: 0 5px;
}}
QPushButton[role='dismissError']:hover {{ background: {t.status_error_hover}; }}
QSpinBox, QDoubleSpinBox {{
    min-height: {ctrl_h}px; background: {t.surface_control};
    border: 1px solid {t.border_default}; border-radius: {r_md}px; padding: 0 6px;
}}
QSpinBox:focus, QDoubleSpinBox:focus {{ border-color: {t.accent_focus}; }}
QTableWidget QComboBox, QTableWidget QSpinBox {{ min-height: {HIT_TARGET['compact_min_height']}px; }}
QTableWidget QLineEdit {{ padding: 2px 5px; }}
QPlainTextEdit#commandEditor {{ font-family: Consolas; font-size: {f_body}pt; }}
QTableView, QListWidget {{
    background: transparent; alternate-background-color: {t.surface_table_alt};
    border: 0; gridline-color: transparent; color: {t.text_primary};
}}
QTableView::item {{ padding: 6px; border-bottom: 1px solid {t.border_row}; }}
QTableView::item:selected, QListWidget::item:selected {{ background: {t.surface_selected}; color: {t.text_selected}; }}
QTableView::item:hover, QListWidget::item:hover {{ background: {t.surface_table_hover}; }}
QTableView#candidateScores::item {{ padding: 2px 6px; }}
QTableWidget::item {{ padding: 2px 5px; }}
QHeaderView::section {{
    background: {t.surface_subtle}; color: {t.text_muted}; border: 0;
    border-bottom: 1px solid {t.border_subtle}; padding: 7px; font-weight: 400;
}}
QHeaderView#candidateScoreHeader::section {{ padding: 3px 7px; }}
QHeaderView#sourceRowGutter::section {{
    padding: 0 4px; border: 0; background: {t.surface_gutter}; color: {t.text_quiet}; font-size: {f_cap}pt;
}}
QScrollArea, QScrollArea > QWidget > QWidget {{ background: transparent; border: 0; }}
QSplitter::handle {{ background: {t.splitter_grip}; border-radius: {r_sm}px; }}
QSplitter::handle:vertical {{ height: 4px; margin: 2px 48px; }}
QSplitter::handle:horizontal {{ width: 4px; margin: 48px 2px; }}
QSplitter::handle:hover {{ background: {t.splitter_hover}; }}
QTableView::corner {{ background: transparent; border: 0; }}
QTableView#candidateScores QTableCornerButton::section {{ background: {t.surface_subtle}; border: 0; }}
QTreeWidget#conditionPreview {{ background: {t.surface_canvas}; border: 0; }}
QTreeWidget#conditionPreview::item {{ min-height: 22px; }}
QTreeWidget#conditionPreview::item:selected {{ background: {t.surface_selected}; color: {t.text_selected}; }}
QProgressBar {{ border: 0; background: {t.accent_progress_track}; max-height: 4px; border-radius: 2px; }}
QProgressBar::chunk {{ background: {t.accent_progress_fill}; border-radius: 2px; }}
QGroupBox {{
    border: 0; border-top: 1px solid {t.border_subtle};
    margin-top: 10px; padding-top: 14px; font-weight: 600; color: {t.text_primary};
}}
QMenu {{ background: {t.surface_menu}; border: 1px solid {t.border_menu}; padding: 5px; color: {t.text_primary}; }}
QMenu::item {{ padding: 7px 22px; }}
QMenu::item:selected {{ background: {t.surface_selected}; color: {t.text_selected}; }}
QCheckBox {{ spacing: {SPACING['sm']}px; }}
QTabWidget::pane {{ border: 0; border-top: 1px solid {t.border_subtle}; }}
QTabBar::tab {{
    background: transparent; border: 0; border-bottom: 2px solid transparent;
    padding: 8px 14px; color: {t.text_muted};
}}
QTabBar::tab:selected {{ border-bottom-color: {t.accent_primary}; color: {t.text_primary}; font-weight: 600; }}
"""


SCROLLBAR_STYLE = scrollbar_style(dark=False)
STYLE = _render_workspace_qss(LIGHT_THEME, "DROPDOWN_ICON", "DROPDOWN_DISABLED_ICON")


def workspace_style(dark: Optional[bool] = None) -> str:
    """Return the semantic token-driven workspace stylesheet."""
    icons = Path(__file__).resolve().parents[1] / "host" / "icons"
    theme = get_theme(dark)
    style = _render_workspace_qss(
        theme,
        (icons / "chevron-down.png").as_posix(),
        (icons / "chevron-down-disabled.png").as_posix(),
    )
    if sys.platform == "darwin":
        style = style.replace("font-family: 'Segoe UI'; ", "").replace("Consolas", "Menlo")
        for points, pixels in FONT_SIZE_MAC_PX.items():
            style = style.replace(f"font-size: {points}pt", f"font-size: {pixels}px")
    return style


def shortcut_keycap(digit, dark: Optional[bool] = None):
    """Render a crisp HiDPI shortcut keycap badge using semantic neutral tokens."""
    theme = get_theme(dark)
    pixmap = QtGui.QPixmap(32, 32)
    pixmap.setDevicePixelRatio(2)
    pixmap.fill(QtCore.Qt.transparent)
    painter = QtGui.QPainter(pixmap)
    painter.setRenderHint(QtGui.QPainter.Antialiasing)
    painter.setPen(QtCore.Qt.NoPen)
    painter.setBrush(QtGui.QColor(theme.status_neutral_bg))
    bounds = QtCore.QRect(0, 0, 16, 16)
    painter.drawRoundedRect(bounds, RADIUS["sm"], RADIUS["sm"])
    painter.setPen(QtGui.QColor(theme.status_neutral_fg))
    font = painter.font()
    font.setPixelSize(11)
    font.setBold(True)
    painter.setFont(font)
    painter.drawText(bounds, QtCore.Qt.AlignCenter, str(digit))
    painter.end()
    return QtGui.QIcon(pixmap)


class ErrorBanner(QtWidgets.QFrame):
    """Non-modal inline error banner replacing blocking modal QMessageBox warnings."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("errorBanner")
        layout = QtWidgets.QHBoxLayout(self)
        layout.setContentsMargins(10, 4, 4, 4)
        self.label = QtWidgets.QLabel()
        self.label.setWordWrap(True)
        self.label.setOpenExternalLinks(False)
        self.label.setProperty("role", "error")
        layout.addWidget(self.label, 1)
        self.dismiss_button = QtWidgets.QPushButton("×")
        self.dismiss_button.setProperty("role", "dismissError")
        self.dismiss_button.setAccessibleName("Dismiss error")
        self.dismiss_button.setToolTip("Dismiss error")
        self.dismiss_button.setAutoDefault(False)
        self.dismiss_button.clicked.connect(self.clear)
        layout.addWidget(self.dismiss_button, 0, QtCore.Qt.AlignTop)
        self.label.installEventFilter(self)
        self.label.hide()
        self.hide()

    def show_message(self, text: str) -> None:
        message = str(text or "").strip()
        if not message:
            self.clear()
            return
        self.label.setText(message)
        self.label.show()
        self.show()

    def clear(self) -> None:
        self.label.clear()
        self.label.hide()
        self.hide()

    def eventFilter(self, watched, event):
        if watched is self.label:
            if event.type() == QtCore.QEvent.ShowToParent:
                self.show()
            elif event.type() == QtCore.QEvent.HideToParent:
                self.hide()
        return super().eventFilter(watched, event)


class StatusLabel(QtWidgets.QLabel):
    """Show operation feedback; supports optional fixed-slot visibility without layout shift."""

    def __init__(
        self,
        parent=None,
        *,
        collapse_when_empty: bool = True,
        elide_single_line: bool = False,
    ):
        super().__init__(parent)
        self._collapse_when_empty = collapse_when_empty
        self._elide_single_line = elide_single_line
        self._full_text = ""
        self._on_text_changed = None
        self.transient_timer = QtCore.QTimer(self)
        self.transient_timer.setSingleShot(True)
        self.transient_timer.setInterval(7000)
        self.transient_timer.timeout.connect(self.clear)

    def setText(self, text):
        self.transient_timer.stop()
        message = str(text)
        self._full_text = message
        super().setText(message)
        if getattr(self, "_elide_single_line", False):
            self.setToolTip(message if message.strip() else "")
        if getattr(self, "_collapse_when_empty", True):
            self.setVisible(bool(message))
        on_text_changed = getattr(self, "_on_text_changed", None)
        if callable(on_text_changed):
            on_text_changed()

    def clear(self):
        self.setText("")

    def set_transient(self, text):
        self.setText(text)
        if text:
            self.transient_timer.start()

    def clear_regular(self):
        if not self.transient_timer.isActive():
            self.clear()

    def paintEvent(self, event):
        if not getattr(self, "_elide_single_line", False):
            super().paintEvent(event)
            return
        painter = QtGui.QPainter(self)
        try:
            rect = self.contentsRect()
            display = self.text().replace("\n", " · ")
            elided = self.fontMetrics().elidedText(
                display, QtCore.Qt.ElideRight, max(0, rect.width())
            )
            group = QtGui.QPalette.Active if self.isEnabled() else QtGui.QPalette.Disabled
            color = self.palette().color(group, self.foregroundRole())
            painter.setPen(color)
            alignment = self.alignment() or (QtCore.Qt.AlignVCenter | QtCore.Qt.AlignLeft)
            painter.drawText(rect, alignment, elided)
        finally:
            painter.end()


class ScopeBadge(QtWidgets.QLabel):
    """High-salience scope indicator ('object' | 'multi' | 'scene') preventing Mode Error."""

    def __init__(self, text: str = "", tone: str = "object", parent=None):
        super().__init__(text, parent)
        self.setProperty("role", "scopeBadge")
        self.set_scope(text, tone)

    def set_scope(self, text: str, tone: str = "object") -> None:
        self.setText(str(text))
        if self.property("tone") != tone:
            self.setProperty("tone", tone)
            style = self.style()
            if style is not None:
                style.unpolish(self)
                style.polish(self)


class InlineFeedbackBar(QtWidgets.QWidget):
    """Zero-layout-shift feedback bar reserving stable space for progress, status, and cancel."""

    def __init__(
        self,
        parent=None,
        *,
        cancel_text: str = "Cancel",
        on_cancel=None,
        collapse_status: bool = True,
    ):
        super().__init__(parent)
        self.setObjectName("inlineFeedbackBar")
        self.setMinimumHeight(HIT_TARGET["feedback_bar_min_height"])
        root = QtWidgets.QVBoxLayout(self)
        root.setContentsMargins(0, 2, 0, 0)
        root.setSpacing(3)

        # Progress bar keeps its height via sizePolicy.retainSizeWhenHidden so
        # starting/stopping background tasks never causes vertical Layout Shift.
        self.progress = QtWidgets.QProgressBar(self)
        self.progress.setRange(0, 1)
        self.progress.setValue(0)
        self.progress.setTextVisible(False)
        self.progress.setFixedHeight(4)
        policy = self.progress.sizePolicy()
        policy.setRetainSizeWhenHidden(True)
        self.progress.setSizePolicy(policy)
        self.progress.hide()
        root.addWidget(self.progress)

        row = QtWidgets.QHBoxLayout()
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(SPACING["sm"])
        self.status = StatusLabel(
            self, collapse_when_empty=collapse_status, elide_single_line=True
        )
        self.status.setProperty("role", "muted")
        self.status.setWordWrap(False)
        status_policy = QtWidgets.QSizePolicy(
            QtWidgets.QSizePolicy.Ignored, QtWidgets.QSizePolicy.Fixed
        )
        status_policy.setRetainSizeWhenHidden(True)
        self.status.setSizePolicy(status_policy)
        if collapse_status:
            self.status.hide()
        row.addWidget(self.status, 1)

        self._action_callback = None
        self.action_button = QtWidgets.QPushButton("", self)
        self.action_button.setAutoDefault(False)
        self.action_button.setProperty("role", "actionLink")
        self.action_button.hide()
        self.action_button.clicked.connect(self._invoke_action)
        row.addWidget(self.action_button, 0)

        self.cancel_button = QtWidgets.QPushButton(cancel_text, self)
        self.cancel_button.setAutoDefault(False)
        self.cancel_button.setProperty("role", "quiet")
        cancel_policy = self.cancel_button.sizePolicy()
        cancel_policy.setRetainSizeWhenHidden(True)
        self.cancel_button.setSizePolicy(cancel_policy)
        self.cancel_button.hide()
        if on_cancel is not None:
            self.cancel_button.clicked.connect(on_cancel)
        row.addWidget(self.cancel_button, 0)
        root.addLayout(row)
        self.status._on_text_changed = self.clear_action
        self.status.transient_timer.timeout.connect(self.clear_action)
        self._sync_reserved_metrics()

    def _invoke_action(self) -> None:
        callback = getattr(self, "_action_callback", None)
        self.clear_action()
        if callable(callback):
            callback()

    def set_action(self, text: str, callback) -> None:
        action_button = getattr(self, "action_button", None)
        if action_button is None:
            self._action_callback = None
            return
        label = str(text or "").strip()
        if not label or not callable(callback):
            self.clear_action()
            return
        self._action_callback = callback
        action_button.setText(label)
        action_button.setEnabled(True)
        action_button.show()

    def clear_action(self) -> None:
        self._action_callback = None
        action_button = getattr(self, "action_button", None)
        if action_button is not None:
            action_button.setText("")
            action_button.setEnabled(False)
            action_button.hide()

    def show_transient(self, text: str, *, action_text: str = "", on_action=None) -> None:
        """Display transient microinteraction feedback with an optional reversible action."""
        self.status.set_transient(text)
        if action_text and callable(on_action):
            self.set_action(action_text, on_action)
        else:
            self.clear_action()

    def set_determinate_progress(
        self,
        value: int,
        maximum: int,
        *,
        text: Optional[str] = None,
        show_cancel: bool = False,
    ) -> None:
        """Display known-total progress without causing vertical layout shift."""
        self.clear_action()
        total = max(1, int(maximum))
        current = max(0, min(total, int(value)))
        self.progress.setRange(0, total)
        self.progress.setValue(current)
        self.progress.show()
        self.cancel_button.setEnabled(bool(show_cancel))
        self.cancel_button.setVisible(bool(show_cancel))
        if text is not None:
            self.status.setText(text)

    def _sync_reserved_metrics(self) -> None:
        # Reserve one full font-scaled line height even when StatusLabel text is
        # empty (word-wrapped QLabels report heightForWidth()==0 when empty),
        # preventing vertical Layout Shift at high DPI (e.g. 144 DPI / 150%).
        line_h = max(self.status.fontMetrics().height() + 4, HIT_TARGET["compact_min_height"])
        self.status.setMinimumHeight(line_h)
        row_h = max(line_h, self.cancel_button.sizeHint().height())
        action_button = getattr(self, "action_button", None)
        if action_button is not None:
            row_h = max(row_h, action_button.sizeHint().height())
        self.setMinimumHeight(max(HIT_TARGET["feedback_bar_min_height"], 4 + 3 + 2 + row_h))

    def changeEvent(self, event) -> None:
        super().changeEvent(event)
        if event.type() in (QtCore.QEvent.FontChange, QtCore.QEvent.StyleChange):
            self._sync_reserved_metrics()

    def set_busy(self, busy: bool, *, text: Optional[str] = None, indeterminate: bool = True) -> None:
        if busy:
            self.clear_action()
            if indeterminate:
                self.progress.setRange(0, 0)
            self.progress.show()
            self.cancel_button.setEnabled(True)
            self.cancel_button.show()
            if text is not None:
                self.status.setText(text)
        else:
            self.progress.setRange(0, 1)
            self.progress.setValue(0)
            self.progress.hide()
            self.cancel_button.setEnabled(False)
            self.cancel_button.hide()
            if text is not None:
                self.status.setText(text)


class ElidedLabel(QtWidgets.QLabel):
    """Keep long file and field names within their layout track without widening panels."""

    def __init__(self, text="", parent=None, *, elide_mode=None):
        super().__init__(text, parent)
        self._elide_mode = QtCore.Qt.ElideMiddle if elide_mode is None else elide_mode
        self._error = False
        self.setTextFormat(QtCore.Qt.PlainText)
        self.setSizePolicy(QtWidgets.QSizePolicy.Ignored, QtWidgets.QSizePolicy.Preferred)
        self.setMinimumWidth(0)

    def set_error(self, error: bool = True) -> None:
        self._error = bool(error)
        self.update()

    def setText(self, text):
        self._error = False
        super().setText(str(text))

    def paintEvent(self, event):
        painter = QtGui.QPainter(self)
        elide_mode = getattr(self, "_elide_mode", QtCore.Qt.ElideMiddle)
        display = self.text().replace("\n", " · ") if elide_mode == QtCore.Qt.ElideRight else self.text()
        text = self.fontMetrics().elidedText(display, elide_mode, self.contentsRect().width())
        if getattr(self, "_error", False):
            color = QtGui.QColor(get_theme().status_error_fg)
        else:
            group = QtGui.QPalette.Active if self.isEnabled() else QtGui.QPalette.Disabled
            color = self.palette().color(group, self.foregroundRole())
        painter.setPen(color)
        painter.drawText(self.contentsRect(), self.alignment() or (QtCore.Qt.AlignVCenter | QtCore.Qt.AlignLeft), text)


def apply_style(panel, name="annotationWorkspace"):
    panel.setObjectName(name)
    panel.setProperty("workspace", "true")
    panel.setAttribute(QtCore.Qt.WA_StyledBackground, True)
    panel.setStyleSheet(workspace_style() + scrollbar_style())


def card(name):
    widget = QtWidgets.QFrame()
    widget.setObjectName(name)
    return widget


def thin_scrollbars(area):
    style = scrollbar_style()
    for bar in (area.verticalScrollBar(), area.horizontalScrollBar()):
        bar.setStyleSheet(style)


__all__ = [
    "ElidedLabel",
    "ErrorBanner",
    "InlineFeedbackBar",
    "SCROLLBAR_STYLE",
    "STYLE",
    "ScopeBadge",
    "StatusLabel",
    "apply_style",
    "card",
    "scrollbar_style",
    "shortcut_keycap",
    "thin_scrollbars",
    "workspace_style",
]
