import os

__version__ = "0.2.0"
BUILD = os.environ.get("HINDSIGHT_BUILD", "")[:7]  # git commit, stamped into the Docker image
