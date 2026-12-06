"""ordi admin CLI entry point: `python -m app.admin_cli`. The code lives in app/admin/."""
import sys

from app.admin.cli import help_text, main, run  # noqa: F401

if __name__ == "__main__":
    sys.exit(main())
