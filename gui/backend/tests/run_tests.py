"""Runs every backend unit test (free, offline, mock engine):

    python -I -X utf8 E:\\cc-free\\gui\\backend\\tests\\run_tests.py [-v] [pattern]

`pattern` filters test files, e.g. `server` -> test_server.py. Also runs the translator tests."""
import os
import sys
import time
import unittest
import warnings

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))


def main(argv):
    verbose = 2 if "-v" in argv else 1
    pats = [a for a in argv if not a.startswith("-")]
    warnings.simplefilter("default")
    loader = unittest.TestLoader()
    suite = unittest.TestSuite()
    for name in sorted(os.listdir(HERE)):
        if name.startswith("test_") and name.endswith(".py") and (not pats or any(p in name for p in pats)):
            suite.addTests(loader.loadTestsFromName(name[:-3]))
    t0 = time.time()
    res = unittest.TextTestRunner(verbosity=verbose).run(suite)
    print("\n%d tests in %.1fs: %s" % (res.testsRun, time.time() - t0, "OK" if res.wasSuccessful() else "FAILED"))
    return 0 if res.wasSuccessful() else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
