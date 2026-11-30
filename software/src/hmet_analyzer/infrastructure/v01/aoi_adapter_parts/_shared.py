"""Module-level objects shared by aoi_adapter_parts mixins."""

import logging

# Same logger name as the original ``logging.getLogger(__name__)`` in aoi_adapter.py,
# so log routing and filtering are unchanged.
logger = logging.getLogger("hmet_analyzer.infrastructure.v01.aoi_adapter")
