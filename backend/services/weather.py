"""Live weather for Andhra Pradesh from Open-Meteo (forecast API, no key).

District coordinates and aliases come from backend/districts.py (backed by the
reference_points table when populated).

The API returns current conditions plus 30 days of history and 16 days of
forecast. Results are cached in memory for 15 minutes per location.
"""
from __future__ import annotations

import threading
import time
from datetime import datetime, timezone
from typing import Optional

import httpx
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from backend import db as db_mod
from backend.db import ReferencePoint
from backend.districts import (
    AP_BOUNDARY,
    AP_DISTRICTS,
    UnknownDistrictError,
    district_names,
    point_in_ap,
    resolve_district_fallback,
)
from backend.schemas import LiveWeatherCurrent, LiveWeatherDaily, LiveWeatherResponse

OPEN_METEO_FORECAST_URL = "https://api.open-meteo.com/v1/forecast"
SOURCE = "open-meteo"
TIMEZONE = "Asia/Kolkata"
CACHE_TTL_SECONDS = 15 * 60
HTTP_TIMEOUT_SECONDS = 20.0
PAST_DAYS = 30
FORECAST_DAYS = 16
CURRENT_FIELDS = "temperature_2m,relative_humidity_2m,precipitation"
DAILY_FIELDS = "temperature_2m_max,temperature_2m_min,precipitation_sum"


class WeatherProviderError(RuntimeError):
    """Open-Meteo could not be reached or returned unusable data."""


class WeatherQueryError(ValueError):
    """The request did not contain one valid district or point."""


class OutsideAndhraPradeshError(ValueError):
    """The supplied latitude/longitude falls outside Andhra Pradesh."""


def resolve_district(
    name: str, db: Optional[Session] = None
) -> tuple[str, float, float]:
    """Return (canonical name, latitude, longitude) from reference_points or fallback."""
    canonical, fallback_lat, fallback_lon = resolve_district_fallback(name)

    close_db = False
    try:
        if db is None:
            db = db_mod.SessionLocal()
            close_db = True
        row = (
            db.query(ReferencePoint)
            .filter(ReferencePoint.district == canonical)
            .first()
        )
        if row is not None:
            return canonical, float(row.lat), float(row.lon)
    except SQLAlchemyError:
        pass
    finally:
        if close_db and db is not None:
            db.close()

    return canonical, fallback_lat, fallback_lon


# ---------------------------------------------------------------- HTTP + cache
_cache: dict[str, tuple[float, LiveWeatherResponse]] = {}
_cache_lock = threading.Lock()


def _now() -> float:
    return time.monotonic()


def clear_cache() -> None:
    """Drop all cached responses (used by tests and manual refreshes)."""
    with _cache_lock:
        _cache.clear()


def _cache_get(key: str) -> LiveWeatherResponse | None:
    now = _now()
    with _cache_lock:
        entry = _cache.get(key)
        if entry is None:
            return None
        expires_at, response = entry
        if expires_at <= now:
            _cache.pop(key, None)
            return None
        return response


def _cache_set(key: str, response: LiveWeatherResponse) -> None:
    with _cache_lock:
        _cache[key] = (_now() + CACHE_TTL_SECONDS, response)


def _fetch(latitude: float, longitude: float) -> dict:
    params = {
        "latitude": latitude,
        "longitude": longitude,
        "current": CURRENT_FIELDS,
        "daily": DAILY_FIELDS,
        "past_days": PAST_DAYS,
        "forecast_days": FORECAST_DAYS,
        "timezone": TIMEZONE,
    }
    try:
        response = httpx.get(
            OPEN_METEO_FORECAST_URL, params=params, timeout=HTTP_TIMEOUT_SECONDS
        )
        response.raise_for_status()
        payload = response.json()
    except httpx.HTTPError as exc:
        raise WeatherProviderError(f"Open-Meteo request failed: {exc}") from exc
    except ValueError as exc:
        raise WeatherProviderError("Open-Meteo returned invalid JSON") from exc

    if not isinstance(payload, dict):
        raise WeatherProviderError("Open-Meteo returned an unexpected response")
    if payload.get("error"):
        reason = payload.get("reason") or "unknown provider error"
        raise WeatherProviderError(f"Open-Meteo error: {reason}")
    return payload


def _as_float(value) -> float | None:
    if value is None or value == "":
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _parse(
    payload: dict,
    *,
    location: str,
    district: str | None,
    latitude: float,
    longitude: float,
) -> LiveWeatherResponse:
    try:
        current_raw = payload["current"]
        daily_raw = payload["daily"]
        dates = daily_raw["time"]
        tmax = daily_raw["temperature_2m_max"]
        tmin = daily_raw["temperature_2m_min"]
        rain = daily_raw["precipitation_sum"]
        if not all(isinstance(seq, list) for seq in (dates, tmax, tmin, rain)):
            raise TypeError("daily fields are not lists")
    except (KeyError, TypeError) as exc:
        raise WeatherProviderError(
            "Open-Meteo response is missing current or daily fields"
        ) from exc

    if not (len(dates) == len(tmax) == len(tmin) == len(rain)):
        raise WeatherProviderError("Open-Meteo daily arrays have different lengths")

    daily = [
        LiveWeatherDaily(
            date=str(dates[i]),
            temperature_max_c=_as_float(tmax[i]),
            temperature_min_c=_as_float(tmin[i]),
            precipitation_mm=_as_float(rain[i]),
        )
        for i in range(len(dates))
    ]
    current = LiveWeatherCurrent(
        time=str(current_raw.get("time") or ""),
        temperature_c=_as_float(current_raw.get("temperature_2m")),
        humidity_pct=_as_float(current_raw.get("relative_humidity_2m")),
        precipitation_mm=_as_float(current_raw.get("precipitation")),
    )

    provider_lat = _as_float(payload.get("latitude"))
    provider_lon = _as_float(payload.get("longitude"))
    return LiveWeatherResponse(
        location=location,
        district=district,
        latitude=provider_lat if provider_lat is not None else latitude,
        longitude=provider_lon if provider_lon is not None else longitude,
        timezone=str(payload.get("timezone") or TIMEZONE),
        current=current,
        daily=daily,
        source=SOURCE,
        fetched_at=datetime.now(timezone.utc).isoformat(),
    )


def get_live_weather(
    district: str | None = None,
    latitude: float | None = None,
    longitude: float | None = None,
) -> LiveWeatherResponse:
    """Fetch current + 30 past + 16 forecast days for a district or point."""
    district = district.strip() if district else None
    has_point = latitude is not None or longitude is not None

    if district and has_point:
        raise WeatherQueryError("Use either district or lat/lon, not both")
    if not district and not has_point:
        raise WeatherQueryError("Provide district or both lat and lon")
    if has_point and (latitude is None or longitude is None):
        raise WeatherQueryError("Provide both lat and lon")

    if district:
        canonical, lat, lon = resolve_district(district)
        location = canonical
        cache_key = f"district:{canonical}"
    else:
        assert latitude is not None and longitude is not None
        if not point_in_ap(latitude, longitude):
            raise OutsideAndhraPradeshError(
                "The supplied latitude/longitude is outside Andhra Pradesh"
            )
        canonical = None
        lat, lon = latitude, longitude
        location = f"{latitude:.4f}, {longitude:.4f}"
        cache_key = f"point:{latitude:.3f},{longitude:.3f}"

    cached = _cache_get(cache_key)
    if cached is not None:
        return cached

    payload = _fetch(lat, lon)
    response = _parse(
        payload,
        location=location,
        district=canonical,
        latitude=lat,
        longitude=lon,
    )
    _cache_set(cache_key, response)
    return response
