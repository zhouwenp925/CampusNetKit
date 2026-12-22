"""Compatibility entry point. See the migration section of README.md."""
from campus_netkit import main
from core.fetcher import fetch

if __name__ == "__main__":
    raise SystemExit(main())
