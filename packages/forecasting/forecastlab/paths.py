"""Where the repository's data and configs are, in a checkout and in the deployed bundle."""
import os
from pathlib import Path


def project_root() -> Path:
    configured = os.environ.get("FORECASTLAB_ROOT")
    if configured:
        return Path(configured).resolve()
    for candidate in [Path.cwd(), *Path(__file__).resolve().parents]:
        if (candidate / "configs" / "research.json").is_file() and (candidate / "data").is_dir():
            return candidate
    raise RuntimeError("ForecastLab's configs and data are missing from the deployment bundle")
