"""Start the unchanged native poller with fork-local membership bookkeeping."""
from main import main

from .membership import register_observer


if __name__ == "__main__":
    register_observer()
    main()
