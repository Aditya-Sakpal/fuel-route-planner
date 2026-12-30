"""Django settings for the fuel route planner (Django 6.1)."""

import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent


def env_bool(name: str, default: bool) -> bool:
    return os.environ.get(name, str(default)).strip().lower() in {"1", "true", "yes", "on"}


# Development defaults so the project runs with zero configuration; override
# through the environment for anything that is not a local demo.
SECRET_KEY = os.environ.get("DJANGO_SECRET_KEY", "dev-only-insecure-key-change-me")
DEBUG = env_bool("DJANGO_DEBUG", True)
ALLOWED_HOSTS = [
    host.strip()
    for host in os.environ.get("DJANGO_ALLOWED_HOSTS", "localhost,127.0.0.1,[::1]").split(",")
    if host.strip()
]

INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "rest_framework",
    "planner",
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    # Route geometry is a long string; gzip cuts the response to about half.
    "django.middleware.gzip.GZipMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]

ROOT_URLCONF = "config.urls"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
            ],
        },
    },
]

WSGI_APPLICATION = "config.wsgi.application"

DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.sqlite3",
        "NAME": BASE_DIR / "db.sqlite3",
    }
}

AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator"},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]

LANGUAGE_CODE = "en-us"
TIME_ZONE = "UTC"
USE_I18N = True
USE_TZ = True

STATIC_URL = "static/"
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

# Route plans and geocoding results are cached so a repeated request does not
# touch the routing API at all. Swap for Redis/Memcached when running several
# worker processes.
CACHES = {
    "default": {
        "BACKEND": "django.core.cache.backends.locmem.LocMemCache",
        "LOCATION": "fuel-route-planner",
        "OPTIONS": {"MAX_ENTRIES": 2000},
    }
}

REST_FRAMEWORK = {
    "DEFAULT_AUTHENTICATION_CLASSES": [],
    "DEFAULT_PERMISSION_CLASSES": ["rest_framework.permissions.AllowAny"],
    "DEFAULT_RENDERER_CLASSES": ["rest_framework.renderers.JSONRenderer"],
    "DEFAULT_PARSER_CLASSES": [
        "rest_framework.parsers.JSONParser",
        "rest_framework.parsers.FormParser",
    ],
    "DEFAULT_THROTTLE_CLASSES": ["rest_framework.throttling.AnonRateThrottle"],
    "DEFAULT_THROTTLE_RATES": {"anon": os.environ.get("API_THROTTLE_RATE", "120/min")},
    "UNAUTHENTICATED_USER": None,
}

FUEL_PLANNER = {
    # Vehicle assumptions from the brief.
    "VEHICLE_RANGE_MILES": 500.0,
    "VEHICLE_MPG": 10.0,
    # A station counts as "on the route" when its city is within this distance
    # of the route line.
    "CORRIDOR_MILES": 5.0,
    # The trip starts with an empty tank, so the first fill-up must happen
    # within this many route miles of the start.
    "START_WINDOW_MILES": 25.0,
    # If nothing is that close, fall back to the nearest station to the start
    # as long as it is within this distance.
    "START_FALLBACK_RADIUS_MILES": 150.0,
    # Cost attributed to making a stop at all (time off the road). It is used
    # only to choose stops, never included in the reported fuel cost. Without
    # it the cheapest plan is full of impractical two-gallon top-ups.
    "STOP_PENALTY_USD": 5.0,
    # Stations are thinned to the cheapest one per segment of this length
    # before optimising, which keeps the optimiser fast on long routes.
    "CANDIDATE_BUCKET_MILES": 10.0,
    # Free routing API (no key): OSRM on OpenStreetMap data. The servers are
    # tried in order, so the second is only used when the first is down.
    "OSRM_BASE_URLS": [
        url.strip()
        for url in os.environ.get(
            "OSRM_BASE_URLS",
            "https://router.project-osrm.org,https://routing.openstreetmap.de/routed-car",
        ).split(",")
        if url.strip()
    ],
    # Free geocoder, used only when a location is not found in the bundled
    # gazetteer (e.g. a street address).
    "NOMINATIM_URL": os.environ.get("NOMINATIM_URL", "https://nominatim.openstreetmap.org/search"),
    "HTTP_USER_AGENT": os.environ.get(
        "HTTP_USER_AGENT", "fuel-route-planner/1.0 (django coding exercise)"
    ),
    "HTTP_TIMEOUT_SECONDS": 20,
    "ROUTE_CACHE_SECONDS": 6 * 60 * 60,
    "GEOCODE_CACHE_SECONDS": 7 * 24 * 60 * 60,
    "FUEL_PRICES_CSV": BASE_DIR / "data" / "fuel-prices-for-be-assessment.csv",
    "GAZETTEER_CSV": BASE_DIR / "data" / "us_places.csv",
    "CITY_OVERRIDES_CSV": BASE_DIR / "data" / "city_overrides.csv",
}
