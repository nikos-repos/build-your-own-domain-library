"""Run all pipeline contract tests with `python -m tests`."""
from collections.abc import Callable
from importlib import import_module
from inspect import isfunction
from pathlib import Path
from pkgutil import iter_modules
from tempfile import TemporaryDirectory
from traceback import format_exc

from . import __path__


def discover_tests() -> list[Callable[[Path], None]]:
    tests = []
    for info in iter_modules(__path__):
        if info.ispkg or not info.name.startswith("test_"):
            continue
        module = import_module(f".{info.name}", __package__)
        tests.extend(
            test for name, test in vars(module).items()
            if name.startswith("test_") and isfunction(test) and test.__module__ == module.__name__
        )
    return tests


def main() -> None:
    tests = discover_tests()
    failures: list[tuple[str, str]] = []
    for test in tests:
        name = test.__name__
        with TemporaryDirectory(prefix=f"{name}-") as directory:
            try:
                test(Path(directory))
            except Exception:
                failures.append((name, format_exc()))
                print(f"FAIL {name}")
            else:
                print(f"PASS {name}")
    if failures:
        print(f"\n{len(failures)}/{len(tests)} contract tests FAILED:")
        for name, tb in failures:
            print(f"\n--- {name} ---\n{tb}")
        raise SystemExit(1)
    print(f"PASS all {len(tests)} contract tests")


if __name__ == "__main__":
    main()
