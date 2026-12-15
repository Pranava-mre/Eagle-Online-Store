import hashlib
import json
import os
import tempfile
from pathlib import Path

from filelock import FileLock


class CartStore:
    def __init__(self, directory):
        self.directory = Path(directory)

    def _paths(self, user_id):
        self.directory.mkdir(parents=True, exist_ok=True)
        name = hashlib.sha256(user_id.encode('utf-8')).hexdigest()
        return self.directory / f'{name}.json', self.directory / f'{name}.lock'

    def _read(self, path):
        if not path.exists():
            return {}
        with path.open(encoding='utf-8') as source:
            cart = json.load(source)
        if not isinstance(cart, dict) or any(not isinstance(key, str) or type(value) is not int or not 1 <= value <= 999 for key, value in cart.items()):
            raise ValueError('Invalid stored cart')
        return cart

    def read(self, user_id):
        path, lock = self._paths(user_id)
        with FileLock(lock, timeout=10):
            return self._read(path)

    def clear(self, user_id):
        path, lock = self._paths(user_id)
        with FileLock(lock, timeout=10):
            path.unlink(missing_ok=True)

    def change(self, user_id, product_id, delta):
        path, lock = self._paths(user_id)
        with FileLock(lock, timeout=10):
            cart = self._read(path)
            quantity = max(0, min(999, cart.get(product_id, 0) + delta))
            if quantity:
                cart[product_id] = quantity
            else:
                cart.pop(product_id, None)
            temporary_path = None
            try:
                with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', dir=self.directory, delete=False) as target:
                    temporary_path = Path(target.name)
                    json.dump(cart, target)
                    target.flush()
                    os.fsync(target.fileno())
                os.replace(temporary_path, path)
            finally:
                if temporary_path and temporary_path.exists():
                    temporary_path.unlink()
            return cart