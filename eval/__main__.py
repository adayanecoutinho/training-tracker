"""Allow `python -m eval` as an alias for the offline/live runner."""

from .runner import main

raise SystemExit(main())
