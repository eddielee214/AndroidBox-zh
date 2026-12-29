import sys

VERSION = "1.24.0"
REPOSITORY = "Wolklaw/Androidbox"
# The Chinese build checks for updates in its own fork, so updating never brings back the English build. The game
# list still comes from the original project
UPDATES_REPOSITORY = "eddielee214/AndroidBox-zh"

if sys.platform == "win32":
    # Windows only fetches a root certificate when something asks it to check one, and Python's own check never
    # does. On a new PC that failed every download with CERTIFICATE_VERIFY_FAILED, so let Windows do the checking
    import truststore

    truststore.inject_into_ssl()
