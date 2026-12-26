"""FleetFlow Delta Lake medallion: Kafka -> Delta bronze/silver/gold.

Modules that import PySpark (``lake``, ``ingest``, ``gold``, ``maintenance``,
``scenario``, ``bench``) need Java and the Delta Lake jars. ``contract``,
``oracle``, ``stats`` and ``verify`` are pure Python (``verify`` reads the tables
with delta-rs, a second, independent Delta implementation).
"""

__all__ = ["__version__"]
__version__ = "0.1.0"
