"""Offline checks for EAD filter selection before airport search."""
import unittest
from unittest.mock import patch

from aip_agent.ead_basic import _choose, _missing_required_filters, search_charts


class FakeOption:
    def __init__(self, value, label):
        self.value = value
        self.label = label

    def get_attribute(self, key):
        return self.value if key == "value" else None

    def inner_text(self):
        return self.label


class FakeSelect:
    def __init__(self, options, accept=True):
        self.options = [FakeOption(value, label) for value, label in options]
        self.accept = accept
        self.selected = "OLD"

    def locator(self, selector):
        if selector == "option":
            return FakeOptions(self.options)
        raise AssertionError(selector)

    def select_option(self, *, value=None, label=None, timeout=None):
        if self.accept:
            self.selected = value if value is not None else next(o.value for o in self.options if o.label == label)

    def input_value(self, timeout=None):
        return self.selected


class FakeOptions:
    def __init__(self, options):
        self.options = options

    def all(self):
        return self.options


class FakeSelects:
    def __init__(self, selects):
        self.selects = selects

    def count(self):
        return len(self.selects)

    def nth(self, index):
        return self.selects[index]


class FakePage:
    def __init__(self, selects):
        self.selects = FakeSelects(selects)

    def locator(self, selector):
        if selector == "select:visible":
            return self.selects
        if selector == "input[type=password]":
            return object()
        raise AssertionError(selector)


class RequiredFilterTests(unittest.TestCase):
    def test_required_scope_filter_names(self):
        self.assertEqual(_missing_required_filters("Belgium (EB)", "Charts", "AD"), [])
        self.assertEqual(_missing_required_filters(None, "Charts", None), ["authority", "part=AD"])

    def test_choose_selects_and_verifies_value(self):
        page = FakePage([FakeSelect([("CH", "Charts"), ("AD", "AD")])])
        self.assertEqual(_choose(page, lambda label: label == "Charts"), "Charts")

    def test_choose_rejects_unapplied_value(self):
        page = FakePage([FakeSelect([("CH", "Charts")], accept=False)])
        self.assertIsNone(_choose(page, lambda label: label == "Charts"))

    def test_missing_required_filter_prevents_search(self):
        page = FakePage([FakeSelect([("A", "A")])] * 3)
        with patch("aip_agent.ead_basic._visible", return_value=False), \
             patch("aip_agent.ead_basic._open_aip_library", return_value=page), \
             patch("aip_agent.ead_basic._choose", return_value=None), \
             patch("aip_agent.ead_basic.inspect", return_value={"fields": []}), \
             patch("aip_agent.ead_basic._click_search") as click_search:
            result = search_charts(page, "EBBR", {"IAC"})
        self.assertEqual(result["status"], "filter_not_applied")
        self.assertIn("authority", result["message"])
        click_search.assert_not_called()


if __name__ == "__main__":
    unittest.main()
