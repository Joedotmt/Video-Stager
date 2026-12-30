"""English UI text doubles as the key in the UTF-8 translation table."""
import csv
from pathlib import Path
import re

from PySide6.QtCore import QLocale, QTranslator
from PySide6.QtGui import QAction
from PySide6.QtWidgets import QAbstractButton, QLabel, QWidget


def fields(text):
    return sorted(re.findall(r"\{[^{}]*\}|[{}]", text))


def read_catalog(path):
    with path.open(encoding="utf-8-sig", newline="") as file:
        rows = csv.DictReader(file)
        catalog = {code: {} for code in rows.fieldnames or () if code}
        if "en" not in catalog:
            return {"en": {}}
        for row in rows:
            source = row["en"]
            if source:
                placeholders = fields(source)
                for code, messages in catalog.items():
                    text = (row[code] or "").strip()
                    if text and fields(text) == placeholders:
                        messages[source] = text
    return catalog


try:
    CATALOG = read_catalog(Path(__file__).with_name("locales.csv"))
except (OSError, UnicodeError, csv.Error):
    CATALOG = {"en": {}}


class Language(QTranslator):
    """Shared by the controls in one editor window."""

    def __init__(self):
        super().__init__()
        self.code = "en"

    def __call__(self, source, **values):
        text = CATALOG[self.code].get(source, source)
        return text.format(**values) if values else text

    def translate(self, context, source, disambiguation=None, n=-1):
        # Standard buttons in Qt confirmation dialogs use the platform theme.
        if context == "QPlatformTheme":
            return CATALOG[self.code].get(source)
        return None

    @staticmethod
    def choices():
        for code in CATALOG:
            name = "English" if code == "en" else QLocale(code).nativeLanguageName() or code
            yield code, name[0].upper() + name[1:]

    def apply(self, captions):
        for setter, source in captions:
            setter(self(source))


def captions(root):
    """Capture static captions once, before filenames, edits or metadata enter the UI."""
    for widget in root.findChildren(QWidget):
        if isinstance(widget, (QLabel, QAbstractButton)) and widget.text() in CATALOG["en"]:
            yield widget.setText, widget.text()
        if widget.toolTip() in CATALOG["en"]:
            yield widget.setToolTip, widget.toolTip()
        if widget.accessibleName() in CATALOG["en"]:
            yield widget.setAccessibleName, widget.accessibleName()
        if widget.accessibleDescription() in CATALOG["en"]:
            yield widget.setAccessibleDescription, widget.accessibleDescription()
    for action in root.findChildren(QAction):
        if action.text() in CATALOG["en"]:
            yield action.setText, action.text()
