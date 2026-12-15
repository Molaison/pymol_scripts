"""Keep the native PyMOL color editor usable and apply its alias to a target."""

def _make_slider_value_integer(slider):
    # Older PyMOL color forms pass RGB * 100 as a float to QSlider.
    set_value = slider.setValue

    def set_integer_value(value):
        set_value(round(value))

    slider.setValue = set_integer_value


def _color_targets(api):
    objects = [name for name in api.get_names("objects")
               if api.get_type(name) == "object:molecule"]
    selections = api.get_names("selections")
    active = api.get_names("selections", enabled_only=1)
    visible = api.get_names("objects", enabled_only=1)
    preferred = next((name for name in ("sele", *active, *visible)
                      if name in active or name in objects), None)
    return selections + objects, preferred


def _add_apply_to_target(form, api):
    from pymol.Qt import QtWidgets

    targets = QtWidgets.QComboBox(form._dialog)
    targets.setObjectName("ppColorAliasTarget")
    form.list_colors.setMinimumSize(235, 185)
    names, preferred = _color_targets(api)
    targets.addItems(names)
    targets.setCurrentIndex(targets.findText(preferred) if preferred else -1)
    apply = QtWidgets.QPushButton("Apply to target", form._dialog)
    apply.setObjectName("ppApplyColorAlias")
    message = QtWidgets.QLabel(form._dialog)
    message.setObjectName("ppColorAliasStatus")
    message.setWordWrap(True)

    def update_button():
        valid = api.get_color_index(form.input_name.text()) >= 0
        apply.setEnabled(valid and bool(targets.currentText()))
        message.clear()

    def apply_color():
        alias, target = form.input_name.text(), targets.currentText()
        names, _ = _color_targets(api)
        if target not in names or api.get_color_index(alias) < 0:
            message.setText("Choose an existing color and target.")
            return
        count = api.count_atoms("%" + target)
        if not count:
            message.setText("The target contains no atoms.")
            return
        api.color_deep(alias, "%" + target, 0)
        message.setText(f"Applied {alias} to {target} ({count} atoms).")

    form.input_name.textChanged.connect(update_button)
    targets.currentTextChanged.connect(update_button)
    apply.clicked.connect(apply_color)
    update_button()
    layout = form._dialog.layout()
    row = layout.rowCount()
    layout.addWidget(QtWidgets.QLabel("Target", form._dialog), row, 0)
    layout.addWidget(targets, row, 1)
    layout.addWidget(apply, row + 1, 0, 1, layout.columnCount())
    layout.addWidget(message, row + 2, 0, 1, layout.columnCount())


def install_color_dialog():
    """Adapt the current native Colors form before its signal handlers are connected."""
    try:
        from pymol.gui import get_qtwindow
    except ImportError:
        # Console-only hosts still register the commands and menus.
        return

    window = get_qtwindow()
    if window is None or not hasattr(window, "load_form"):
        return
    native_load_form = getattr(window, "_pp_native_load_form", window.load_form)

    def load_form(name, dialog=None):
        form = native_load_form(name, dialog)
        if name == "colors":
            for slider in (form.slider_R, form.slider_G, form.slider_B):
                _make_slider_value_integer(slider)
            _add_apply_to_target(form, window.cmd)
        return form

    window._pp_native_load_form = native_load_form
    window.load_form = load_form
