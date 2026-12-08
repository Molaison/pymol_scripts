import unittest
from types import SimpleNamespace
from unittest import mock

from pymolplugins.annotation.review_controller import ScoreController


class ScoreButtonVisibilityTests(unittest.TestCase):
    def _controller(self, columns):
        button = mock.Mock()
        dialog = SimpleNamespace(close=mock.Mock(), setWindowTitle=mock.Mock())
        panel = SimpleNamespace(
            _table_mode="active",
            review=SimpleNamespace(form=SimpleNamespace(score_button=button)),
            score_dialog=dialog,
        )
        owner = SimpleNamespace(STATE=SimpleNamespace(
            source_mode="csv", dataset=object(), display_columns=columns,
        ))
        controller = SimpleNamespace(panel=panel, owner=owner)
        return controller, button, dialog

    def test_no_score_columns_hides_the_button_and_closes_the_dialog(self):
        controller, button, dialog = self._controller([])
        ScoreController.refresh(controller)
        button.setVisible.assert_called_once_with(False)
        dialog.close.assert_called_once()

    def test_selected_score_columns_keep_the_button_available(self):
        controller, button, dialog = self._controller(["iptm"])
        controller.__dict__.update(
            signature=None, rules_revision=0, future=None, summary=None,
            timer=SimpleNamespace(start=mock.Mock(), stop=mock.Mock()),
        )
        owner = controller.owner
        owner.STATE.dataset_generation = 1
        owner.STATE.entries = []
        owner.STATE.sampling = {}
        owner.STATE.current_entry = lambda: None
        owner.STATE.score_guidance = {}
        owner.STATE.filtered_count = 0
        controller.panel.score_footer = SimpleNamespace(show_scores=mock.Mock())
        ScoreController.refresh(controller, 1)
        button.setVisible.assert_called_once_with(True)


if __name__ == "__main__":
    unittest.main()
