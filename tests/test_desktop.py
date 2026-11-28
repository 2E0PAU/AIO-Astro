import subprocess
import sys
from pathlib import Path


def test_desktop_workflow_in_separate_qt_process(tmp_path, desktop_env):
    result = subprocess.run(
        [sys.executable, str(Path(__file__).with_name("desktop_smoke.py")), str(tmp_path)],
        env=desktop_env,
        capture_output=True,
        text=True,
        timeout=45,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "shutdown passed" in result.stdout


def test_mount_and_chart_workflow_in_separate_qt_process(tmp_path, desktop_env):
    result = subprocess.run(
        [sys.executable, str(Path(__file__).with_name("mount_desktop_smoke.py")), str(tmp_path)],
        env=desktop_env,
        capture_output=True,
        text=True,
        timeout=45,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "profiles passed" in result.stdout


def test_imaging_controls_with_alpaca_peer_in_separate_qt_process(tmp_path, desktop_env):
    result = subprocess.run(
        [sys.executable, str(Path(__file__).with_name("imaging_desktop_smoke.py")), str(tmp_path)],
        env=desktop_env,
        capture_output=True,
        text=True,
        timeout=45,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "recovery passed" in result.stdout


def test_colour_capture_preview_and_fits_in_separate_qt_process(tmp_path, desktop_env):
    result = subprocess.run(
        [sys.executable, str(Path(__file__).with_name("colour_desktop_smoke.py")), str(tmp_path)],
        env=desktop_env,
        capture_output=True,
        text=True,
        timeout=45,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "ordering passed" in result.stdout


def test_sky_atlas_workflow_in_separate_qt_process(tmp_path, desktop_env):
    result = subprocess.run(
        [
            sys.executable,
            str(Path(__file__).with_name("sky_atlas_desktop_smoke.py")),
            str(tmp_path),
        ],
        env=desktop_env,
        capture_output=True,
        text=True,
        timeout=180,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "tonight and bodies passed" in result.stdout
    assert len(list(tmp_path.glob("sky-atlas-*.png"))) >= 10
    assert (tmp_path / "config" / "sites.json").exists()


def test_seestar_presets_rotation_and_ladder_in_separate_qt_process(tmp_path, desktop_env):
    result = subprocess.run(
        [sys.executable, str(Path(__file__).with_name("seestar_desktop_smoke.py")), str(tmp_path)],
        env=desktop_env,
        capture_output=True,
        text=True,
        timeout=90,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "exposure ladder passed" in result.stdout
    assert len(list(tmp_path.glob("seestar-*.png"))) == 4
