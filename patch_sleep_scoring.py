from __future__ import annotations

from importlib.util import find_spec
from pathlib import Path


def patch_module(module_name: str, buggy: str, fixed: str, label: str) -> None:
    spec = find_spec(module_name)
    if spec is None or spec.origin is None:
        raise RuntimeError(f"Could not locate {module_name}.")

    module_path = Path(spec.origin)
    source = module_path.read_text(encoding="utf-8")
    if fixed in source:
        print(f"sleep_scoring {label} fix already applied.")
        return
    if buggy not in source:
        raise RuntimeError(
            f"Unexpected {label} implementation in {module_path}; "
            "the compatibility fix was not applied."
        )

    module_path.write_text(source.replace(buggy, fixed, 1), encoding="utf-8")
    print(f"Applied sleep_scoring {label} fix.")


def main() -> None:
    patch_module(
        "sleep_scoring.utils.gui.popup",
        '''        item = QtWidgets.QTableWidgetItem()
        self.table.setHorizontalHeaderItem(0, item)
        item = self.table.horizontalHeaderItem(0)
        item.setText("Keys")
        self.table.setHorizontalHeaderItem(1, item)
        item = self.table.horizontalHeaderItem(1)
        item.setText("Description")''',
        '''        self.table.setHorizontalHeaderItem(
            0, QtWidgets.QTableWidgetItem("Keys")
        )
        self.table.setHorizontalHeaderItem(
            1, QtWidgets.QTableWidgetItem("Description")
        )''',
        "shortcut-table ownership",
    )
    patch_module(
        "sleep_scoring.gui.sleep.interface.ui_elements.ui_menu",
        "        self._topoW.setMaximumWidth(300 * (1 + .7 * viz))",
        "        self._topoW.setMaximumWidth(int(300 * (1 + .7 * viz)))",
        "maximum-width integer",
    )


if __name__ == "__main__":
    main()
