"""Local weather and simple resilience alerts via Open-Meteo (free, no API key)."""

from __future__ import annotations

import logging
from dataclasses import dataclass, field

import requests

log = logging.getLogger(__name__)

API = "https://api.open-meteo.com/v1/forecast"

WMO = {
    0: "Clear", 1: "Mostly clear", 2: "Partly cloudy", 3: "Overcast",
    45: "Fog", 48: "Freezing fog",
    51: "Light drizzle", 53: "Drizzle", 55: "Heavy drizzle",
    56: "Freezing drizzle", 57: "Freezing drizzle",
    61: "Light rain", 63: "Rain", 65: "Heavy rain",
    66: "Freezing rain", 67: "Freezing rain",
    71: "Light snow", 73: "Snow", 75: "Heavy snow", 77: "Snow grains",
    80: "Showers", 81: "Heavy showers", 82: "Violent showers",
    85: "Snow showers", 86: "Heavy snow showers",
    95: "Thunderstorms", 96: "Thunderstorms, hail", 99: "Severe thunderstorms, hail",
}


@dataclass
class Weather:
    line: str
    alerts: list[str] = field(default_factory=list)


def _t(c: float, imperial: bool) -> str:
    return f"{round(c * 9 / 5 + 32)}°F" if imperial else f"{round(c)}°C"


def _speed(kmh: float, imperial: bool) -> str:
    return f"{round(kmh / 1.609)} mph" if imperial else f"{round(kmh)} km/h"


def _rain(mm: float, imperial: bool) -> str:
    return f"{mm / 25.4:.1f} in" if imperial else f"{mm:.0f} mm"


def summarise(data: dict, wcfg: dict) -> Weather:
    d = data["daily"]
    imperial = wcfg.get("units") == "imperial"
    th = wcfg.get("alerts", {})
    i = 0  # today
    tmax, tmin = d["temperature_2m_max"][i], d["temperature_2m_min"][i]
    rain = d["precipitation_sum"][i] or 0.0
    pop = d.get("precipitation_probability_max", [None])[i]
    gust = d["wind_gusts_10m_max"][i] or 0.0
    uv = (d.get("uv_index_max") or [None])[i]
    code = d["weather_code"][i]
    sunrise = d["sunrise"][i][-5:]
    sunset = d["sunset"][i][-5:]

    parts = [
        WMO.get(code, "—"),
        f"{_t(tmin, imperial)} to {_t(tmax, imperial)}",
        f"rain {pop}% ({_rain(rain, imperial)})" if pop is not None else f"rain {_rain(rain, imperial)}",
        f"gusts {_speed(gust, imperial)}",
        f"sun {sunrise}–{sunset}",
    ]
    name = wcfg.get("location_name")
    line = (f"{name}: " if name else "") + " · ".join(parts)

    alerts = []
    tonight_min = min(d["temperature_2m_min"][: 2]) if len(d["temperature_2m_min"]) > 1 else tmin
    if tmax >= th.get("heat_c", 32):
        alerts.append(f"Heat: up to {_t(tmax, imperial)} today. Water, shade, check on vulnerable people.")
    if tonight_min <= th.get("frost_c", 0):
        alerts.append(f"Frost: down to {_t(tonight_min, imperial)}. Protect pipes, plants and pets.")
    if gust >= th.get("gust_kmh", 65):
        alerts.append(f"Wind: gusts of {_speed(gust, imperial)}. Secure loose items outside.")
    if rain >= th.get("rain_mm", 25):
        alerts.append(f"Heavy rain: {_rain(rain, imperial)} expected. Check drains, avoid flood-prone roads.")
    if code in (95, 96, 99):
        alerts.append("Thunderstorms forecast. Unplug sensitive electronics if storms are close.")
    if code in (56, 57, 66, 67, 48):
        alerts.append("Freezing conditions: icy roads and paths likely.")
    if uv is not None and uv >= th.get("uv_index", 8):
        alerts.append(f"UV index {round(uv)}: limit midday sun exposure.")
    return Weather(line=line, alerts=alerts)


def fetch_weather(cfg: dict) -> Weather | None:
    wcfg = cfg["weather"]
    if not wcfg.get("enabled"):
        return None
    params = {
        "latitude": wcfg["latitude"],
        "longitude": wcfg["longitude"],
        "daily": ",".join([
            "weather_code", "temperature_2m_max", "temperature_2m_min",
            "precipitation_sum", "precipitation_probability_max",
            "wind_gusts_10m_max", "uv_index_max", "sunrise", "sunset",
        ]),
        "timezone": cfg["newspaper"]["timezone"] or "auto",
        "forecast_days": 2,
    }
    try:
        resp = requests.get(
            API, params=params, timeout=cfg["http"]["timeout"],
            headers={"User-Agent": cfg["http"]["user_agent"]},
        )
        resp.raise_for_status()
        return summarise(resp.json(), wcfg)
    except (requests.RequestException, KeyError, ValueError, TypeError) as exc:
        log.warning("weather failed: %s", exc)
        return None
