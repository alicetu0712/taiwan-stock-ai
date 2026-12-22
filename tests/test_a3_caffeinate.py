"""
A3 Caffeinate Sleep Prevention Tests — CA01-CA10

Verifies that hybrid_shadow_cron_integrated.py launches caffeinate -i -w <PID>
at startup to prevent system sleep during the entire cron pipeline execution.

Scope:
  _start_caffeinate() — launches caffeinate, returns Popen or None
  _log_power_source() — queries pmset -g batt, logs result
  _cli()              — calls both before run_cron_pipeline()
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT))

import scripts.hybrid_shadow_cron_integrated as cron

# ---------------------------------------------------------------------------
# CA01  caffeinate Popen called with correct args
# ---------------------------------------------------------------------------


def test_CA01_popen_args_correct():
    """`caffeinate -i -w <OUR_PID>` must be the exact Popen arguments."""
    with (
        patch("shutil.which", return_value="/usr/bin/caffeinate"),
        patch("subprocess.Popen") as mock_popen,
    ):
        mock_proc = MagicMock()
        mock_proc.pid = 99999
        mock_popen.return_value = mock_proc

        cron._start_caffeinate()

    mock_popen.assert_called_once()
    args = mock_popen.call_args[0][0]
    assert args[0] == "caffeinate"
    assert "-i" in args
    assert "-w" in args
    assert str(os.getpid()) in args


# ---------------------------------------------------------------------------
# CA02  caffeinate watches the CURRENT process PID (not main.py PID)
# ---------------------------------------------------------------------------


def test_CA02_watches_current_pid():
    """The -w argument must be THIS process's PID, not a child's."""
    captured_args: list[list[str]] = []

    def _fake_popen(args, **kwargs):
        captured_args.append(list(args))
        m = MagicMock()
        m.pid = 12345
        return m

    with (
        patch("shutil.which", return_value="/usr/bin/caffeinate"),
        patch("subprocess.Popen", side_effect=_fake_popen),
    ):
        cron._start_caffeinate()

    assert captured_args, "Popen was not called"
    args = captured_args[0]
    w_idx = args.index("-w")
    assert args[w_idx + 1] == str(
        os.getpid()
    ), f"Expected PID={os.getpid()}, got {args[w_idx + 1]}"


# ---------------------------------------------------------------------------
# CA03  caffeinate pipes use DEVNULL (no blocking on stdout/stderr)
# ---------------------------------------------------------------------------


def test_CA03_devnull_pipes():
    """caffeinate stdout/stderr must be DEVNULL to prevent pipe blocking."""
    with (
        patch("shutil.which", return_value="/usr/bin/caffeinate"),
        patch("subprocess.Popen") as mock_popen,
    ):
        m = MagicMock()
        m.pid = 11111
        mock_popen.return_value = m

        cron._start_caffeinate()

    kwargs = mock_popen.call_args[1]
    assert kwargs.get("stdout") == subprocess.DEVNULL, "stdout must be DEVNULL"
    assert kwargs.get("stderr") == subprocess.DEVNULL, "stderr must be DEVNULL"


# ---------------------------------------------------------------------------
# CA04  caffeinate unavailable → returns None, no crash
# ---------------------------------------------------------------------------


def test_CA04_caffeinate_not_found_returns_none():
    """When caffeinate is not in PATH, _start_caffeinate must return None gracefully."""
    with (
        patch("shutil.which", return_value=None),
        patch("subprocess.Popen") as mock_popen,
    ):
        result = cron._start_caffeinate()

    assert result is None
    mock_popen.assert_not_called()


# ---------------------------------------------------------------------------
# CA05  Popen exception → returns None, no crash
# ---------------------------------------------------------------------------


def test_CA05_popen_exception_handled():
    """If Popen raises OSError, _start_caffeinate must return None, not propagate."""
    with (
        patch("shutil.which", return_value="/usr/bin/caffeinate"),
        patch("subprocess.Popen", side_effect=OSError("permission denied")),
    ):
        result = cron._start_caffeinate()

    assert result is None


# ---------------------------------------------------------------------------
# CA06  returns Popen object on success
# ---------------------------------------------------------------------------


def test_CA06_returns_popen_on_success():
    """_start_caffeinate must return the Popen object when successful."""
    mock_proc = MagicMock()
    mock_proc.pid = 55555

    with (
        patch("shutil.which", return_value="/usr/bin/caffeinate"),
        patch("subprocess.Popen", return_value=mock_proc),
    ):
        result = cron._start_caffeinate()

    assert result is mock_proc


# ---------------------------------------------------------------------------
# CA07  _log_power_source calls pmset -g batt
# ---------------------------------------------------------------------------


def test_CA07_power_source_calls_pmset():
    """_log_power_source must call subprocess.run with pmset -g batt."""
    mock_result = MagicMock()
    mock_result.stdout = "Now drawing from 'AC Power'\n -InternalBattery-0 100%\n"

    with (
        patch("subprocess.run", return_value=mock_result) as mock_run,
        patch("scripts.hybrid_shadow_cron_integrated._log"),
    ):
        cron._log_power_source()

    mock_run.assert_called_once()
    args = mock_run.call_args[0][0]
    assert args == ["pmset", "-g", "batt"]


# ---------------------------------------------------------------------------
# CA08  _log_power_source exception → no crash
# ---------------------------------------------------------------------------


def test_CA08_power_source_exception_handled():
    """If pmset is unavailable or raises, _log_power_source must not propagate."""
    with (
        patch("subprocess.run", side_effect=FileNotFoundError("pmset not found")),
        patch("scripts.hybrid_shadow_cron_integrated._log"),
    ):
        cron._log_power_source()  # must not raise


# ---------------------------------------------------------------------------
# CA09  _cli() calls _log_power_source and _start_caffeinate before run_cron_pipeline
# ---------------------------------------------------------------------------


def test_CA09_cli_calls_power_and_caffeinate_before_pipeline():
    """
    In _cli(), _log_power_source() and _start_caffeinate() must be called
    before run_cron_pipeline().
    """
    call_order: list[str] = []

    def _fake_power():
        call_order.append("power")

    def _fake_caff():
        call_order.append("caffeinate")
        return None

    def _fake_pipeline(**kwargs):
        call_order.append("pipeline")
        return {"status": "DRY_RUN_OK", "steps": {}}

    with (
        patch.object(cron, "_log_power_source", side_effect=_fake_power),
        patch.object(cron, "_start_caffeinate", side_effect=_fake_caff),
        patch.object(cron, "run_cron_pipeline", side_effect=_fake_pipeline),
        patch("sys.argv", ["cron.py"]),  # no --execute flag
        patch("sys.exit"),
    ):
        cron._cli()

    assert "power" in call_order
    assert "caffeinate" in call_order
    assert "pipeline" in call_order
    assert call_order.index("power") < call_order.index(
        "pipeline"
    ), f"_log_power_source must precede run_cron_pipeline. order={call_order}"
    assert call_order.index("caffeinate") < call_order.index(
        "pipeline"
    ), f"_start_caffeinate must precede run_cron_pipeline. order={call_order}"


# ---------------------------------------------------------------------------
# CA10  caffeinate does NOT run during --status or --check-missed (read-only paths)
# ---------------------------------------------------------------------------


def test_CA10_caffeinate_not_called_in_status_path():
    """--status should not start caffeinate (read-only, no pipeline execution)."""
    caffeinate_called = []

    def _fake_caff():
        caffeinate_called.append(True)

    with (
        patch.object(cron, "_start_caffeinate", side_effect=_fake_caff),
        patch.object(cron, "print_status"),
        patch("sys.argv", ["cron.py", "--status"]),
        patch("sys.exit", side_effect=SystemExit(0)),
    ):
        try:
            cron._cli()
        except SystemExit:
            pass

    assert (
        not caffeinate_called
    ), "_start_caffeinate must not be called in --status path"
