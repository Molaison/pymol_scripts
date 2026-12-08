import unittest
from types import SimpleNamespace
from unittest import mock

from pymolplugins.annotation.review_controller import ReviewController


class QuickDigitScopeTests(unittest.TestCase):
    def _controller(self, targets):
        stub = SimpleNamespace(
            form=SimpleNamespace(fields=[{"values": ["Good", "Bad"], "type": "single"}]),
            quick_label=mock.Mock(),
            save=mock.Mock(),
        )
        stub.targets = lambda: targets
        return stub

    def test_multi_selection_digit_labels_without_saving_the_batch(self):
        stub = self._controller(("r1", "r2", "r3"))
        ReviewController.quick_digit(stub, 1)
        stub.quick_label.assert_called_once_with("Good")
        stub.save.assert_not_called()

    def test_single_selection_digit_saves_immediately(self):
        stub = self._controller(("r1",))
        ReviewController.quick_digit(stub, 2)
        stub.quick_label.assert_called_once_with("Bad")
        stub.save.assert_called_once_with(quick=True)


if __name__ == "__main__":
    unittest.main()
