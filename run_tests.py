"""Run the whole Kalshi Desk test suite:  python run_tests.py   (exit code 0 = all passed)"""
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
SUITES = ["tests/test_e2e.py", "tests/test_ws.py", "tests/test_alerts.py", "tests/test_research.py", "tests/test_clv.py", "tests/test_auth.py", "tests/test_weather.py", "tests/test_sports.py", "tests/test_mm.py", "tests/test_breakers.py", "tests/test_scaling.py", "tests/test_studies.py", "tests/test_history.py", "tests/test_fairvalue.py", "tests/test_gapwatch.py", "tests/test_goldfv.py", "tests/test_gasfv.py", "tests/test_gaswatch.py", "tests/test_mentions.py", "tests/test_polywatch.py", "tests/test_flowwatch.py", "tests/test_finalwatch.py", "tests/test_rfqlog.py", "tests/test_rainwatch.py", "tests/test_favwatch.py", "tests/test_propsmaker.py", "tests/test_studies2.py", "tests/test_goldlive.py", "tests/test_catalog.py", "tests/test_scoreboard.py", "tests/test_ratelimit.py", "tests/test_arb.py", "tests/test_relocate.py", "tests/test_fedwatch.py"]

failed = []
for s in SUITES:
    print(f"\n######## {s}")
    r = subprocess.run([sys.executable, str(ROOT / s)], cwd=ROOT)
    if r.returncode != 0:
        failed.append(s)
print("\nALL SUITES PASSED" if not failed else f"\nFAILED SUITES: {failed}")
sys.exit(1 if failed else 0)
