"""The database versions RomM supports, readable without the app's settings."""

# Queries use JSON_OVERLAPS (MariaDB 10.9, MySQL 8.0.17); 10.11 is the oldest
# MariaDB LTS still receiving fixes.
MIN_MARIADB_VERSION = (10, 11)
MIN_MYSQL_VERSION = (8, 0, 17)

# These are integers because the tuple (19, 1) would count as newer than (19,).
MIN_POSTGRESQL_MAJOR = 16
NEWEST_TESTED_POSTGRESQL_MAJOR = 19
# The version the example compose file uses for new installs.
DEFAULT_POSTGRESQL_MAJOR = 19
