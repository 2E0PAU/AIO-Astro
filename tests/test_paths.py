"""Prepared vendor runtimes resolve outside a source checkout, in a documented order."""

import sys

import pytest

from aio_astro import paths
from aio_astro.adapters.asi.camera import default_sdk_path
from aio_astro.adapters.astap import default_astap_paths
from aio_astro.adapters.eaf import default_eaf_path


@pytest.fixture
def isolated(monkeypatch, tmp_path):
    monkeypatch.setenv("AIO_ASTRO_CONFIG_DIR", str(tmp_path / "config"))
    monkeypatch.delenv(paths.VENDOR_ENV, raising=False)
    monkeypatch.setattr(paths, "source_checkout", lambda: None)
    monkeypatch.setattr(sys, "frozen", False, raising=False)
    return tmp_path


def touch(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"prepared")
    return path


def test_this_checkout_is_detected_and_listed_before_user_copies():
    checkout = paths.source_checkout()
    assert checkout is not None and (checkout / "pyproject.toml").is_file()
    roots = paths.runtime_roots("zwo")
    assert checkout / "vendor/zwo/downloads/runtime" in roots
    assert roots.index(checkout / "vendor/zwo/downloads/runtime") < len(roots) - 1


def test_override_bundle_and_user_directories_are_searched_in_priority_order(isolated, monkeypatch):
    bundle = isolated / "App.app/Contents/Frameworks"
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "_MEIPASS", str(bundle), raising=False)
    monkeypatch.setenv(paths.VENDOR_ENV, str(isolated / "override"))
    assert paths.runtime_roots("eaf") == (
        isolated / "override/eaf/runtime",
        bundle / "vendor/eaf/runtime",
        isolated / "config/vendor/eaf/runtime",
    )
    user = touch(isolated / "config/vendor/eaf/runtime/mac_arm64/libEAFFocuser.dylib")
    assert paths.find_runtime_file("eaf", "mac_arm64", "libEAFFocuser.dylib") == user
    bundled = touch(bundle / "vendor/eaf/runtime/mac_arm64/libEAFFocuser.dylib")
    assert paths.find_runtime_file("eaf", "mac_arm64", "libEAFFocuser.dylib") == bundled


def test_missing_runtimes_leave_defaults_empty_for_explicit_selection(isolated):
    assert default_sdk_path() == ""
    assert default_eaf_path() == ""
    assert default_astap_paths() == ("", "")


def test_user_copies_supply_installed_build_defaults(isolated, monkeypatch):
    monkeypatch.setattr("platform.machine", lambda: "arm64")
    runtime = isolated / "config/vendor"
    sdk = touch(runtime / "zwo/runtime/mac_arm64/libASICamera2.dylib")
    eaf = touch(runtime / "eaf/runtime/mac_arm64/libEAFFocuser.dylib")
    cli = touch(runtime / "astap/runtime/arm64/astap_cli")
    (runtime / "astap/runtime/d80").mkdir(parents=True)
    assert default_sdk_path() == str(sdk)
    assert default_eaf_path() == str(eaf)
    assert default_astap_paths() == (str(cli), str(runtime / "astap/runtime/d80"))


def test_unknown_component_is_rejected():
    with pytest.raises(ValueError):
        paths.runtime_roots("other")
