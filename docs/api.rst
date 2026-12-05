API reference
=============

Client
------

.. autoclass:: pyfred.FredClient
   :members:
   :undoc-members:
   :show-inheritance:

Cache
-----

.. data:: pyfred.DEFAULT_CACHE_DIR

   Pass as ``cache_dir`` to cache in ``~/.cache/pyfred``.

   The cache is off by default (``cache_dir=None``): FRED's terms of use
   prohibit storing, caching or archiving FRED content, so turning the cache
   on is the user's responsibility under those terms. The home directory is
   resolved when the client is constructed, not at import.
   The sentinel comes from `wrapkit <https://github.com/hmorao95/wrapkit>`_.

Codes
-----

.. data:: pyfred.UNITS

   FRED's ``units`` transformations: ``lin`` (levels), ``chg``, ``ch1``,
   ``pch``, ``pc1``, ``pca``, ``cch``, ``cca`` and ``log``, with their
   descriptions.

.. data:: pyfred.FREQUENCIES

   FRED's ``frequency`` codes for aggregating to a lower frequency: ``d``,
   ``w``, ``bw``, ``m``, ``q``, ``sa``, ``a`` and the weekly and biweekly
   codes with a fixed end day (``wef``, ``bwew``, ...).

.. data:: pyfred.AGGREGATIONS

   FRED's ``aggregation_method`` codes: ``avg``, ``sum`` and ``eop``.

.. data:: pyfred.OUTPUT_TYPES

   FRED's ``output_type`` codes: 1 by real-time period, 2 by vintage date
   (all observations), 3 by vintage date (new and revised observations
   only), 4 initial release only.

Constants
---------

.. data:: pyfred.EARLIEST

   ``1776-07-04``, the earliest real-time day: ``realtime_start=EARLIEST``
   with ``realtime_end=LATEST`` reads every vintage.

.. data:: pyfred.LATEST

   ``9999-12-31``, the latest real-time day; a ``realtime_end`` of this
   ("still current") becomes NaT in the frames.

.. data:: pyfred.BASE_URL

   Root of the FRED API, ``https://api.stlouisfed.org/fred``.

.. data:: pyfred.KEY_ENV

   ``FRED_API_KEY``, the environment variable read for the API key.

Command line
------------

.. autofunction:: pyfred.main
