"""进程内注册表替身，供客户端测试隔离真实用户注册表。"""


class _Key:
    def __init__(self, path):
        self.path = path

    def __enter__(self):
        return self

    def __exit__(self, *args):
        pass


class FakeWinReg:
    HKEY_CURRENT_USER = object()
    KEY_SET_VALUE = 2
    REG_SZ = 1
    REG_DWORD = 4

    def __init__(self):
        self.keys = {}

    def CreateKeyEx(self, root, path, reserved=0, access=0):
        self.keys.setdefault(path, {})
        return _Key(path)

    def OpenKey(self, root, path):
        if path not in self.keys:
            raise FileNotFoundError(path)
        return _Key(path)

    def SetValueEx(self, key, name, reserved, kind, value):
        self.keys[key.path][name] = (value, kind)

    def QueryValueEx(self, key, name):
        try:
            return self.keys[key.path][name]
        except KeyError:
            raise FileNotFoundError(name) from None

    def DeleteValue(self, key, name):
        try:
            del self.keys[key.path][name]
        except KeyError:
            raise FileNotFoundError(name) from None

    def DeleteKey(self, root, path):
        try:
            del self.keys[path]
        except KeyError:
            raise FileNotFoundError(path) from None


def install():
    from clipsync_win import registry

    fake = FakeWinReg()
    registry._winreg = lambda: fake
    return fake
