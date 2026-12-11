import unittest
from types import SimpleNamespace
from unittest import mock

from pymolplugins.annotation.review_controller import ScoreController


class ScoreButtonVisibilityTests(unittest.TestCase):
    def _controller(self, columns):
        button = mock.Mock()
        button.isChecked.return_value = True
        footer = SimpleNamespace(setVisible=mock.Mock(), show_scores=mock.Mock())
        panel = SimpleNamespace(
            _table_mode="active",
            review=SimpleNamespace(form=SimpleNamespace(score_button=button)),
            score_footer=footer,
        )
        owner = SimpleNamespace(STATE=SimpleNamespace(
            source_mode="csv", dataset=object(), display_columns=columns,
        ))
        controller = SimpleNamespace(panel=panel, owner=owner)
        return controller, button, footer

    def test_no_score_columns_hide_the_score_controls(self):
        controller, button, footer = self._controller([])
        ScoreController.refresh(controller)
        button.setVisible.assert_called_once_with(False)
        footer.setVisible.assert_called_once_with(False)

    def test_selected_score_columns_show_scores_by_default(self):
        controller, button, footer = self._controller(["iptm"])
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
        ScoreController.refresh(controller, 1)
        button.setVisible.assert_called_once_with(True)
        footer.setVisible.assert_called_once_with(True)
        button.isChecked.return_value = False
        ScoreController.refresh(controller, 1)
        footer.setVisible.assert_called_with(False)


if __name__ == "__main__":
    unittest.main()
