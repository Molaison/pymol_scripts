import unittest
import threading
import time

from pymolplugins.annotation import persistence


class PersistencePendingTests(unittest.TestCase):
    def tearDown(self):
        persistence.flush_writes()

    def test_flush_writes_clears_completed_pending_entries(self):
        persistence.submit_write(("state", "a"), lambda: None)
        persistence.submit_write(("state", "b"), lambda: None)

        persistence.flush_writes()

        self.assertEqual(persistence._pending, {})

    def test_cancelling_a_queued_write_does_not_deadlock_the_caller(self):
        gate = threading.Event()
        try:
            persistence.submit_write(("state", "slow"), lambda: gate.wait(5))
            time.sleep(0.1)
            persistence.submit_write(("state", "queued"), lambda: None)
            time.sleep(0.1)

            returned = threading.Event()
            worker = threading.Thread(
                target=lambda: (persistence.submit_write(("state", "queued"), lambda: None),
                                returned.set()),
                daemon=True,
            )
            worker.start()
            self.assertTrue(returned.wait(2), "submit_write deadlocked while cancelling a queued write")
        finally:
            gate.set()
            persistence.flush_writes()


if __name__ == "__main__":
    unittest.main()
