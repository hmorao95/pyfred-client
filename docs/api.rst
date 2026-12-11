API reference
=============

Client
------

.. autoclass:: pyfred.FredClient
   :members:
   :undoc-members:
   :show-inheritance:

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

.. data:: pyfred.V2_URL

   Root of FRED API version 2, ``https://api.stlouisfed.org/fred/v2``, used by
   :meth:`pyfred.FredClient.release_observations`.

.. data:: pyfred.DEFAULT_RATE

   The default request rate, 0.5 a second (one request every 2 seconds, the
   ``Crawl-delay`` of the API host).

.. data:: pyfred.RATE_LIMIT

   FRED's request limit, the fastest rate a client may ask for: 120 requests
   a minute (2 a second for version 2).

.. data:: pyfred.KEY_ENV

   ``FRED_API_KEY``, the environment variable read for the API key.

Command line
------------

.. autofunction:: pyfred.main
