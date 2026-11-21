"""최근 것만 남기는 작은 기억 (DESIGN 8절 "같은 입력이면 다시 받지 않는다").

같은 입력으로 이미 전개한 결과(fill.py, text.py)와, 실행할 때 채워 화면·PNG에 쓴 값(hook.py)을 Python 메모리에 둔다.
프로세스가 사는 동안만 남는다. 훅은 이벤트 루프에서, 노드 실행은 실행 스레드에서 부르므로 잠근다.
"""

import threading
from collections import OrderedDict

SIZE = 256


class Memo:
    def __init__(self, size=SIZE):
        self.size = size
        self._lock = threading.Lock()
        self._items = OrderedDict()

    def get(self, key):
        with self._lock:
            if key not in self._items:
                return None
            self._items.move_to_end(key)
            return self._items[key]

    def put(self, key, value):
        with self._lock:
            self._items[key] = value
            self._items.move_to_end(key)
            while len(self._items) > self.size:
                self._items.popitem(last=False)

    def clear(self):
        with self._lock:
            self._items.clear()

    def __len__(self):
        with self._lock:
            return len(self._items)
