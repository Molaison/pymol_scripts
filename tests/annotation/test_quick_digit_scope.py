import unittest
from types import SimpleNamespace
from unittest import mock

from pymolplugins.annotation import review_controller as rc
from pymolplugins.annotation.review_controller import ReviewController


class QuickDigitScopeTests(unittest.TestCase):
    def _controller(
        self,
        targets,
        *,
        current="r1",
        save_on_click=True,
        can_save=True,
        enabled=True,
        current_value="",
    ):
        field = {"name": "quality", "values": ["Good", "Bad"], "type": "single", "required": False}
        form = SimpleNamespace(
            fields=[field],
            values={"quality": current_value},
            isEnabled=mock.Mock(return_value=enabled),
            can_save=mock.Mock(return_value=can_save),
            set_value=mock.Mock(),
        )
        panel = SimpleNamespace(
            save_on_label_click_cb=SimpleNamespace(isChecked=lambda: save_on_click),
        )
        owner = SimpleNamespace(
            STATE=SimpleNamespace(current_entry_id=lambda: current),
        )
        stub = SimpleNamespace(
            form=form,
            panel=panel,
            owner=owner,
            quick_label=mock.Mock(),
            save=mock.Mock(),
            _advance_clicked=mock.Mock(),
        )
        stub.targets = lambda: targets
        stub._should_quick_save = lambda: ReviewController._should_quick_save(stub)
        stub._field_clicked = lambda name, value, *, quick=False: ReviewController._field_clicked(
            stub, name, value, quick=quick
        )
        return stub

    def test_multi_selection_digit_stages_draft_without_saving_the_batch(self):
        stub = self._controller(("r1", "r2", "r3"), current="r1", save_on_click=True)
        with mock.patch.object(rc.QtWidgets.QApplication, "keyboardModifiers", return_value=rc.QtCore.Qt.NoModifier):
            ReviewController.quick_digit(stub, 1)
        stub.form.set_value.assert_called_once_with(stub.form.fields[0], "Good", dirty=True)
        stub.save.assert_not_called()

    def test_unchecked_save_on_click_digit_stages_draft_without_saving(self):
        stub = self._controller(("r1",), current="r1", save_on_click=False)
        with mock.patch.object(rc.QtWidgets.QApplication, "keyboardModifiers", return_value=rc.QtCore.Qt.NoModifier):
            ReviewController.quick_digit(stub, 1)
        stub.form.set_value.assert_called_once_with(stub.form.fields[0], "Good", dirty=True)
        stub.save.assert_not_called()

    def test_offscreen_single_selection_digit_stages_draft_without_saving(self):
        stub = self._controller(("r3",), current="r1", save_on_click=True)
        with mock.patch.object(rc.QtWidgets.QApplication, "keyboardModifiers", return_value=rc.QtCore.Qt.NoModifier):
            ReviewController.quick_digit(stub, 1)
        stub.form.set_value.assert_called_once_with(stub.form.fields[0], "Good", dirty=True)
        stub.save.assert_not_called()

    def test_offscreen_single_selection_click_stages_draft_without_saving(self):
        stub = self._controller(("r3",), current="r1", save_on_click=True)
        with mock.patch.object(rc.QtWidgets.QApplication, "keyboardModifiers", return_value=rc.QtCore.Qt.NoModifier):
            ReviewController._field_clicked(stub, "quality", "Good")
        stub.form.set_value.assert_called_once_with(stub.form.fields[0], "Good", dirty=True)
        stub.save.assert_not_called()

    def test_single_displayed_selection_digit_saves_immediately(self):
        stub = self._controller(("r1",), current="r1", save_on_click=True)
        with mock.patch.object(rc.QtWidgets.QApplication, "keyboardModifiers", return_value=rc.QtCore.Qt.NoModifier):
            ReviewController.quick_digit(stub, 2)
        stub.form.set_value.assert_called_once_with(stub.form.fields[0], "Bad", dirty=True)
        stub.save.assert_called_once_with(quick=True, stay=False)

    def test_should_quick_save_requires_can_save(self):
        stub = self._controller(("r1",), current="r1", save_on_click=True, can_save=False)
        self.assertFalse(ReviewController._should_quick_save(stub))

    def test_advance_clicked_blocks_offscreen_selection(self):
        stub = self._controller(("r3",), current="r1", save_on_click=True)
        ReviewController._advance_clicked(stub)
        stub.save.assert_not_called()

        stub_displayed = self._controller(("r1",), current="r1", save_on_click=True)
        ReviewController._advance_clicked(stub_displayed)
        stub_displayed.save.assert_called_once_with(force_advance=True)


if __name__ == "__main__":
    unittest.main()
