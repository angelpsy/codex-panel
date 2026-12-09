"""Local operator credentials; token persistence is selected by bootstrap."""
import secrets


class LocalCredentials:
    def __init__(self, load):
        self.load = load
        self.value = ''

    def initialize(self):
        self.value = self.load()
        return self.value

    def verify(self, token):
        return bool(self.value) and secrets.compare_digest(token.encode('utf-8'), self.value.encode('utf-8'))
