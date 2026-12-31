#!/usr/bin/env python3
"""Short project commands for Trade Republic login, export and calculation.

The long pytr commands are stored here:
  login:  uvx --from git+https://github.com/pytr-org/pytr.git@refs/pull/392/merge pytr login \
              --store_credentials --v2
  export: uvx --from git+https://github.com/pytr-org/pytr.git@refs/pull/392/merge pytr dl_docs \
              tr_export --export-transactions --export-format csv --v2
  calc:   compute_avg_cost.py --events tr_export/all_events.json ...
  csv:    compute_avg_cost.py csv --events tr_export/all_events.json ...

pytr normally stores credentials/cookies in ~/.pytr. This wrapper patches pytr
so the files stay in the project-local .pytr/ folder (gitignored).
"""

import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
# GitHub's merge ref combines the current pytr master with the fixes from PR #392
# (SSP_CORPORATE_ACTION_DIVIDEND_EQUIVALENT -> TAXES). Switch back to
# "git+https://github.com/pytr-org/pytr.git" once that PR is merged or closed.
PYTR_SPEC = "git+https://github.com/pytr-org/pytr.git@refs/pull/392/merge"
PYTR_DIR_NAME = ".pytr"


def local_pytr_dir(root=ROOT):
    """Return the project-local pytr directory."""
    return Path(root) / PYTR_DIR_NAME


def configure_pytr_paths(api_module, account_module, root=ROOT):
    """Patch pytr so credentials and cookies use the project-local .pytr folder."""
    base_dir = local_pytr_dir(root)
    credentials_file = base_dir / "credentials"
    api_module.BASE_DIR = base_dir
    api_module.CREDENTIALS_FILE = credentials_file
    api_module.COOKIES_FILE = base_dir / "cookies.txt"
    account_module.BASE_DIR = base_dir
    account_module.CREDENTIALS_FILE = credentials_file


def _pytr_local_main(argv=None):
    """Run pytr in-process with project-local credentials/cookies."""
    if argv is None:
        argv = sys.argv[1:]
    # pytr is provided by the uvx environment at runtime, not by .venv.
    import pytr.account as account  # pyright: ignore[reportMissingImports]
    import pytr.api as api  # pyright: ignore[reportMissingImports]
    import pytr.main as pytr_main  # pyright: ignore[reportMissingImports]

    base_dir = local_pytr_dir()
    base_dir.mkdir(parents=True, exist_ok=True)
    configure_pytr_paths(api, account)
    sys.argv = ["pytr", *argv]
    pytr_main.main()


def _run_pytr(args):
    """Run pytr from the cached uvx environment and route it to project .pytr."""
    if shutil.which("uvx") is None:
        raise SystemExit(
            "uvx wurde nicht gefunden. Bitte uv installieren: https://docs.astral.sh/uv/"
        )
    cmd = [
        "uvx",
        "--from",
        PYTR_SPEC,
        "python",
        str(Path(__file__).resolve()),
        "_pytr",
        *args,
    ]
    result = subprocess.run(cmd, cwd=ROOT, check=False)
    raise SystemExit(result.returncode)


def _run_calc(args, command=None):
    """Run compute_avg_cost.py from the project root."""
    cmd = [sys.executable, str(ROOT / "compute_avg_cost.py")]
    if command:
        cmd.append(command)
    if "--events" not in args:
        cmd.extend(["--events", str(ROOT / "tr_export" / "all_events.json")])
    cmd.extend(args)
    result = subprocess.run(cmd, cwd=ROOT, check=False)
    raise SystemExit(result.returncode)


def _print_usage():
    print("Kurzbefehle:")
    print("  python tr.py login [pytr-Optionen]")
    print("  python tr.py export [pytr-Optionen]")
    print("  python tr.py calc [compute_avg_cost-Optionen]")
    print("  python tr.py csv [compute_avg_cost-Optionen]")


def main(argv=None):
    if argv is None:
        argv = sys.argv[1:]
    if not argv or argv[0] in ("-h", "--help"):
        _print_usage()
        raise SystemExit(0 if argv else 2)
    command, extra = argv[0], argv[1:]
    if command == "login":
        _run_pytr(["login", "--store_credentials", "--v2", *extra])
    elif command == "export":
        args = [
            "dl_docs",
            str(ROOT / "tr_export"),
            "--export-transactions",
            "--export-format",
            "csv",
            "--v2",
            *extra,
        ]
        _run_pytr(args)
    elif command == "calc":
        _run_calc(extra)
    elif command == "csv":
        _run_calc(extra, command="csv")
    elif command == "_pytr":
        _pytr_local_main(extra)
    else:
        _print_usage()
        raise SystemExit(2)


if __name__ == "__main__":
    main()
