"""Tests of the package as a whole: its exports and System settings that need no hardware."""

import logging
import unittest

import openpogs
from tetra3 import Tetra3

logging.disable(logging.INFO)  # Keep test output readable


class TestExports(unittest.TestCase):
    def test_star_import(self):
        namespace = {}
        exec('from openpogs import *', namespace)
        for name in openpogs.__all__:
            self.assertIn(name, namespace)


class TestSystem(unittest.TestCase):
    def test_set_tetra3(self):
        system = openpogs.System()
        self.addCleanup(system.deinitialize)
        tetra3 = Tetra3('default_database')
        system.tetra3 = tetra3
        self.assertIs(system.tetra3, tetra3)


if __name__ == '__main__':
    unittest.main()
