"""Mixin modules composing V01AOIAdapter (see ..aoi_adapter).

Each module holds one cohesive group of adapter methods moved verbatim from
aoi_adapter.py.  Cross-group calls go through ``self`` and resolve on the
composed class, so the mixins do not import aoi_adapter.py.
"""
