# scraper/scraper.py
# Bootstrap config is no longer re-exported here as bare globals -- call
# `scraper.config.get_settings()` for the live BootstrapSettings singleton
# instead of relying on `scraper.scraper.<NAME>` (see scraper/config.py).
from scraper.config import get_settings, override_settings  # noqa: F401

# Re-export all the sub-modules
from scraper.logging import *
from scraper.state import *
from scraper.resilience import *
from scraper.db import *
from scraper.browser import *
from scraper.facebook_parser import *
from scraper.vision import *
from scraper.notifications import *
from scraper.jobs import *

from scraper.runtime_state import runtime_state
from scraper.logging import get_log_buffer

# Note: scraper.scrape_phases is intentionally *not* imported here (even
# though jobs.py/scrape_phases.py form a lazy two-way dependency via
# deferred imports inside function bodies). Re-exporting anything from it
# at module level would make `scraper.scraper`'s import order depend on
# whether `scrape_phases` or `scraper` gets imported first, which broke
# when either module was imported standalone (e.g. `import
# scraper.scrape_phases` before anything imports `scraper.scraper`).

# Explicitly re-export private names that are accessed directly in tests
from scraper.db import _current_vision_month
from scraper.vision import _parse_azure_vision_response
