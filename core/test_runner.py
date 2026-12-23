from unittest import TextTestResult

from django.core.cache import cache
from django.test.runner import DiscoverRunner


class FreshCountersResult(TextTestResult):
    """The cache is not rolled back like the database, so empty the rate-limit counters before each test."""
    def startTest(self, test):
        cache.clear()
        super().startTest(test)


class Runner(DiscoverRunner):
    def get_resultclass(self):
        return super().get_resultclass() or FreshCountersResult
