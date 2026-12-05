"""The executable bootstrap must print Unicode even with a Windows code page."""

from pathlib import Path
import subprocess
import sys


def test_bootstrap_reconfigures_windows_output_before_loading_cli():
    entry = Path(__file__).resolve().parents[3] / "cgc_entry.py"
    script = """
import runpy, sys, types
sys.stdout.reconfigure(encoding='cp1252')
sys.stderr.reconfigure(encoding='cp1252')
# Isolate the bootstrap from application imports and exercise actual I/O.
sys.modules['codegraphcontext.cli.main'] = types.SimpleNamespace(app=lambda: None)
sys.platform = 'win32'
runpy.run_path(sys.argv[1], run_name='bootstrap_test')
print('📊 graph 日本語')
print('✓ ready', file=sys.stderr)
"""
    result = subprocess.run([sys.executable, "-c", script, str(entry)], capture_output=True, check=True)
    assert result.stdout.decode("utf-8").strip() == "📊 graph 日本語"
    assert result.stderr.decode("utf-8").strip() == "✓ ready"
