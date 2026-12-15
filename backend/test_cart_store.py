import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor

from backend.cart_store import CartStore


class CartStoreTest(unittest.TestCase):
    def test_isolation_and_concurrent_updates(self):
        with tempfile.TemporaryDirectory() as directory:
            store = CartStore(directory)
            with ThreadPoolExecutor(max_workers=8) as executor:
                list(executor.map(lambda _: store.change('user-1', 'item', 1), range(30)))
            self.assertEqual(store.read('user-1'), {'item': 30})
            self.assertEqual(store.read('user-2'), {})
            self.assertEqual(store.change('user-2', 'item', 1), {'item': 1})
            self.assertEqual(store.read('user-1'), {'item': 30})