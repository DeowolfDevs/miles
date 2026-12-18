"""On the road: weather along a route, weather alerts, and truck stops / truck parking nearby.

All free, keyless services:
    OSRM demo server          driving route (car routing: distances and times are estimates)
    Open-Meteo                hourly forecast at points along the route
    National Weather Service  active alerts (US only)
    OpenStreetMap Nominatim   town names for points on the route
    OpenStreetMap Overpass    truck stops and truck parking
"""

import math
import time
import urllib.parse
from datetime import timedelta, timezone

from . import clock, config, net, web

OSRM = "https://router.project-osrm.org/route/v1/driving/"
TRUCK_SLOWDOWN = 1.15      # trucks run slower than the car estimate
MAX_POINTS = 8
TRUCK_BRANDS = "Pilot|Flying J|Love's|Loves|TA|TravelCenters|Petro|Sapp Bros|Kwik Trip|Buc-ee's|AMBEST|Roady's|Road Ranger"


def _miles(a, b):
    lat1, lon1, lat2, lon2 = map(math.radians, (a[1], a[0], b[1], b[0]))
    h = math.sin((lat2 - lat1) / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin((lon2 - lon1) / 2) ** 2
    return 3958.8 * 2 * math.asin(math.sqrt(h))


def _place(text):
    if text and text.strip().lower() in ("home", "house"):
        loc = config.load().get("location") or {}
        if loc.get("lat") is not None:
            return loc
    loc = web.geocode(text)
    if not loc:
        raise ValueError(f"I couldn't find “{text}”. Try 'City, State'.")
    return loc


def route(a, b):
    """(total miles, hours for a truck, [lon, lat] points) between two geocoded places."""
    url = f"{OSRM}{a['lon']},{a['lat']};{b['lon']},{b['lat']}?overview=full&geometries=geojson"
    r = net.get_json(url, timeout=30)
    if r.get("code") != "Ok" or not r.get("routes"):
        raise ValueError("I couldn't work out a route between those places.")
    rt = r["routes"][0]
    return rt["distance"] / 1609.34, rt["duration"] / 3600 * TRUCK_SLOWDOWN, rt["geometry"]["coordinates"]


def sample(points, total_miles, n):
    """n+1 points spread evenly along the route, with their mile marker."""
    step = total_miles / max(n, 1)
    out, run, target = [(0.0, points[0])], 0.0, step
    for p, q in zip(points, points[1:]):
        seg = _miles(p, q)
        while seg and run + seg >= target and len(out) < n:
            f = (target - run) / seg
            out.append((target, [p[0] + (q[0] - p[0]) * f, p[1] + (q[1] - p[1]) * f]))
            target += step
        run += seg
    out.append((total_miles, points[-1]))
    return out


def town(lat, lon):
    try:
        r = net.get_json("https://nominatim.openstreetmap.org/reverse?" + net.qs(
            {"lat": f"{lat:.4f}", "lon": f"{lon:.4f}", "format": "jsonv2", "zoom": 10}), timeout=15)
        a = r.get("address", {})
        name = a.get("city") or a.get("town") or a.get("village") or a.get("county") or ""
        state = a.get("state", "")
        return ", ".join(x for x in (name, _state_abbr(state)) if x) or f"{lat:.2f},{lon:.2f}"
    except Exception:
        return f"{lat:.2f},{lon:.2f}"


def _state_abbr(state):
    return STATES.get(state, state)


def alerts(lat, lon):
    """Active NWS alerts at a point (US only). Returns short headlines."""
    try:
        r = net.get_json(f"https://api.weather.gov/alerts/active?point={lat:.4f},{lon:.4f}", timeout=15,
                         headers={"Accept": "application/geo+json"})
    except Exception:
        return []
    out = []
    for f in r.get("features", [])[:3]:
        p = f.get("properties", {})
        if p.get("event"):
            out.append(p["event"] + (f" until {p['ends'][11:16]}" if p.get("ends") else ""))
    return out


def route_weather(origin, destination, depart=""):
    a, b = _place(origin), _place(destination)
    miles, hours, points = route(a, b)
    start = clock.parse_local(depart) if depart else clock.now()
    n = max(1, min(MAX_POINTS - 1, int(miles // 120) or 1))
    stops = sample(points, miles, n)
    imperial = (config.load().get("units") or "imperial") == "imperial"
    params = {"latitude": ",".join(f"{p[1]:.4f}" for _, p in stops),
              "longitude": ",".join(f"{p[0]:.4f}" for _, p in stops),
              "hourly": "temperature_2m,weather_code,precipitation_probability,wind_gusts_10m,visibility",
              "forecast_days": 7, "timezone": "GMT",
              "temperature_unit": "fahrenheit" if imperial else "celsius",
              "wind_speed_unit": "mph" if imperial else "kmh"}
    data = net.get_json("https://api.open-meteo.com/v1/forecast?" + net.qs(params), timeout=30)
    data = data if isinstance(data, list) else [data]
    u = "°F" if imperial else "°C"
    lines = [f"{a['name']} → {b['name']}: about {miles:,.0f} mi, ~{hours:.1f} h of driving "
             f"(car route, truck-adjusted; not truck-restricted routing)."]
    worries = []
    for i, (mile, p) in enumerate(stops):
        eta = start + timedelta(hours=hours * (mile / miles if miles else 0))
        h = data[i].get("hourly", {}) if i < len(data) else {}
        times = h.get("time", [])
        key = eta.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:00")
        if key in times:
            j = times.index(key)
            temp, code = h["temperature_2m"][j], h["weather_code"][j]
            rain, gust = h["precipitation_probability"][j], h["wind_gusts_10m"][j]
            vis = h.get("visibility", [None] * (j + 1))[j]
            cond = web.WEATHER_CODES.get(code, "mixed")
            desc = f"{round(temp)}{u}, {cond}" + (f", {rain}% precip" if rain and rain >= 30 else "") \
                   + (f", gusts {round(gust)}" + (" mph" if imperial else " km/h") if gust and gust >= 35 else "")
            if vis is not None and vis < 1600:
                desc += ", low visibility"
            if code in (56, 57, 66, 67, 71, 73, 75, 77, 85, 86, 95, 96, 99) or (gust and gust >= 45) or (vis and vis < 800):
                worries.append(mile)
        else:
            desc = "beyond the 7-day forecast"
        name = town(p[1], p[0]) if i not in (0, len(stops) - 1) else (a["name"] if i == 0 else b["name"])
        if i not in (0, len(stops) - 1):
            time.sleep(1.0)   # Nominatim asks for at most one request a second
        warn = alerts(p[1], p[0])
        lines.append(f"• mile {mile:,.0f} {name} ~{eta.strftime('%a %I:%M %p').replace(' 0', ' ')}: {desc}"
                     + (f"\n   ⚠️ {'; '.join(warn)}" if warn else ""))
    if worries:
        lines.append("Watch out for the ⚠️/rough stretches above: snow, ice, storms or strong gusts.")
    lines.append("Times assume leaving " + clock.friendly(start) + " with no stops.")
    return "\n".join(lines)


def truck_stops(near, radius_miles=25):
    loc = _place(near)
    r_m = int(min(max(float(radius_miles or 25), 2), 60) * 1609)
    lat, lon = loc["lat"], loc["lon"]
    q = f"""[out:json][timeout:25];(
nwr["amenity"="fuel"]["hgv"="yes"](around:{r_m},{lat},{lon});
nwr["amenity"="fuel"]["brand"~"{TRUCK_BRANDS}",i](around:{r_m},{lat},{lon});
nwr["amenity"="parking"]["hgv"~"yes|designated"](around:{r_m},{lat},{lon});
nwr["highway"="rest_area"]["hgv"~"yes|designated"](around:{r_m},{lat},{lon});
);out center tags 60;"""
    r = _overpass(q)
    seen, rows = set(), []
    for el in r.get("elements", []):
        t = el.get("tags", {})
        plat = el.get("lat") or el.get("center", {}).get("lat")
        plon = el.get("lon") or el.get("center", {}).get("lon")
        if plat is None:
            continue
        kind = "truck parking" if t.get("amenity") == "parking" else "rest area" if t.get("highway") == "rest_area" \
            else "fuel"
        name = t.get("name") or t.get("brand") or kind.title()
        key = (name.lower(), round(plat, 2), round(plon, 2))
        if key in seen:
            continue
        seen.add(key)
        dist = _miles([lon, lat], [plon, plat])
        extras = []
        if kind == "fuel" and t.get("fuel:diesel") == "yes":
            extras.append("diesel")
        if t.get("shower") == "yes" or t.get("amenity:shower") == "yes":
            extras.append("showers")
        if t.get("capacity:hgv") or (kind != "fuel" and t.get("capacity")):
            extras.append(f"{t.get('capacity:hgv') or t.get('capacity')} spots")
        addr = " ".join(x for x in (t.get("addr:street"), t.get("addr:city")) if x)
        rows.append((dist, f"{name} — {kind}, {dist:.1f} mi" + (f" ({', '.join(extras)})" if extras else "")
                     + (f", {addr}" if addr else "")
                     + f"\n   https://www.google.com/maps/search/?api=1&query={plat:.5f},{plon:.5f}"))
    if not rows:
        return f"I didn't find truck stops or truck parking within {radius_miles} miles of {loc['name']} in OpenStreetMap."
    rows.sort()
    return (f"Near {loc['name']} (from OpenStreetMap; call ahead for parking):\n"
            + "\n".join(r for _, r in rows[:8]))


OVERPASS = ("https://overpass-api.de/api/interpreter", "https://overpass.kumi.systems/api/interpreter",
            "https://maps.mail.ru/osm/tools/overpass/api/interpreter")


def _overpass(q):
    """Public Overpass servers are often busy; try each in turn."""
    body = ("data=" + urllib.parse.quote(q)).encode()
    last = None
    for url in OVERPASS:
        try:
            return net.request("POST", url, data=body, timeout=60,
                               headers={"Content-Type": "application/x-www-form-urlencoded"})
        except Exception as e:
            last = e
    raise ValueError(f"The map service for truck stops is busy right now ({str(last)[:80]}). Try again in a few minutes.")


STATES = {"Alabama": "AL", "Alaska": "AK", "Arizona": "AZ", "Arkansas": "AR", "California": "CA", "Colorado": "CO",
          "Connecticut": "CT", "Delaware": "DE", "Florida": "FL", "Georgia": "GA", "Hawaii": "HI", "Idaho": "ID",
          "Illinois": "IL", "Indiana": "IN", "Iowa": "IA", "Kansas": "KS", "Kentucky": "KY", "Louisiana": "LA",
          "Maine": "ME", "Maryland": "MD", "Massachusetts": "MA", "Michigan": "MI", "Minnesota": "MN",
          "Mississippi": "MS", "Missouri": "MO", "Montana": "MT", "Nebraska": "NE", "Nevada": "NV",
          "New Hampshire": "NH", "New Jersey": "NJ", "New Mexico": "NM", "New York": "NY", "North Carolina": "NC",
          "North Dakota": "ND", "Ohio": "OH", "Oklahoma": "OK", "Oregon": "OR", "Pennsylvania": "PA",
          "Rhode Island": "RI", "South Carolina": "SC", "South Dakota": "SD", "Tennessee": "TN", "Texas": "TX",
          "Utah": "UT", "Vermont": "VT", "Virginia": "VA", "Washington": "WA", "West Virginia": "WV",
          "Wisconsin": "WI", "Wyoming": "WY"}
