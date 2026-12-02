"""
Reverse geocoding: GPS coordinates -> real address.
Uses Nominatim (OpenStreetMap's free API, no key needed).

Rate limit: max 1 request per second - built in below.
"""

import requests
import time

def reverse_geocode(lat, lng):
    """Returns a dict with road, city, state, full address - or None on failure."""
    url = "https://nominatim.openstreetmap.org/reverse"
    params = {
        "lat": lat,
        "lon": lng,
        "format": "json"
    }
    headers = {
        "User-Agent": "PotholeDetectionProject/1.0"   # Nominatim requires this
    }

    try:
        response = requests.get(url, params=params, headers=headers, timeout=5)
        response.raise_for_status()
        data = response.json()

        address = data.get("address", {})
        return {
            "full_address": data.get("display_name"),
            "road": address.get("road"),
            "suburb": address.get("suburb") or address.get("neighbourhood"),
            "city": address.get("city") or address.get("town") or address.get("village"),
            "district": address.get("county") or address.get("state_district"),
            "state": address.get("state"),
            "country": address.get("country"),
            "country_code": address.get("country_code"),
            "postcode": address.get("postcode"),
        }
    except Exception as e:
        print(f"Geocoding failed for ({lat}, {lng}): {e}")
        return None


if __name__ == "__main__":
    # quick test
    result = reverse_geocode(16.1656, 75.6503)
    print(result)
    time.sleep(1)  # respect rate limit if calling multiple times
