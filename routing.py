"""
Decides which authority a complaint should be routed to, based on
the detection's address/road name, with smart TO and CC tagging.
"""

AUTHORITIES = {
    "ghmc_golconda": {
        "department": "Greater Hyderabad Municipal Corporation (GHMC) — Golconda jurisdiction",
        "jurisdiction": "Golconda / Langar Houz, Hyderabad municipal roads",
        "officer_title": "Zonal Commissioner (Golconda); Commissioner, GHMC",
        # Published in the Telangana MA&UD directory. Keep the local office
        # first, with the corporation Commissioner copied for visibility.
        "to": ["zcgolcondaghmc@gmail.com"],
        "cc": ["commissioner-ghmc@gov.in"],
        "phone": "040-23224564",
        "portal": "https://www.ghmc.gov.in/",
        "source_url": "https://www.telangana.gov.in/departments/municipal-administration-urban-development/",
        "match_method": "GPS reverse-geocoded GHMC jurisdiction and Golconda locality matched to the Telangana government contact directory",
    },
    "nhai": {
        "department": "National Highways Authority of India (NHAI)",
        "jurisdiction": "National Highway Corridor (NH)",
        "officer_title": "Project Director, PIU & Highway Maintenance Division",
        "to": [
            "piubagalkot@nhai.org",
            "ro-bangalore@nhai.org"
        ],
        "cc": [
            "deo.bagalkot@gmail.com",       # Deputy Commissioner & Head of District Road Safety Committee
            "sp-bgk-kar@nic.in",            # Superintendent of Police (Traffic & Road Safety)
            "grievances.ipgrs@karnataka.gov.in"
        ],
        "portal": "https://pgportal.gov.in/"
    },
    "pwd": {
        "department": "Karnataka Public Works Department (PWD)",
        "jurisdiction": "State Highway (SH) / Major District Road",
        "officer_title": "Executive Engineer (Highways & Bridges Division)",
        "to": [
            "ee_pwd_bgk@karnataka.gov.in",
            "se_pwd_belagavi@karnataka.gov.in"
        ],
        "cc": [
            "deo.bagalkot@gmail.com",       # Deputy Commissioner & District Magistrate
            "sp-bgk-kar@nic.in",            # Traffic Police Division
            "grievances.ipgrs@karnataka.gov.in"
        ],
        "portal": "https://ipgrs.karnataka.gov.in/"
    },
    "municipal": {
        "department": "Bagalkote City Municipal Council (CMC)",
        "jurisdiction": "City Municipal / Urban Ward Road",
        "officer_title": "Municipal Commissioner & Ward Assistant Executive Engineer (AEE)",
        "to": [
            "commissioner.bagalkote@gmail.com",
            "itcell.cmcbgk@gmail.com"
        ],
        "cc": [
            "deo.bagalkot@gmail.com",       # District Magistrate / DC Bagalkote
            "sp-bgk-kar@nic.in",            # Traffic Police Division
            "grievances.ipgrs@karnataka.gov.in"
        ],
        "portal": "https://ipgrs.karnataka.gov.in/"
    }
}


def route_complaint(address: str | None, *, city: str | None = None,
                    district: str | None = None, state: str | None = None,
                    country: str | None = None) -> dict | None:
    """Route only when location is confirmed inside this project's coverage."""
    address_upper = (address or "").upper()
    city_upper = (city or "").upper()
    district_upper = (district or "").upper()
    state_upper = (state or "").upper()
    country_upper = (country or "").upper()

    if country_upper and country_upper not in {"INDIA", "IN"}:
        return None

    # GHMC contacts are only selected when the reverse-geocoded address
    # explicitly identifies GHMC. A generic "Hyderabad" city match could
    # cross into another municipal corporation after jurisdiction changes.
    in_ghmc = any(tag in address_upper for tag in (
        "GREATER HYDERABAD MUNICIPAL CORPORATION", " GHMC", "GHMC,"
    ))
    if in_ghmc and state_upper in {"TELANGANA", "TG"}:
        if "GOLCONDA" in address_upper or "LANGAR HOUZ" in address_upper or "LANGARHOUZ" in address_upper:
            return AUTHORITIES["ghmc_golconda"]
        # We can identify GHMC, but not a verified local zone. Route to the
        # corporation's published Commissioner rather than guessing a ward.
        return {
            "department": "Greater Hyderabad Municipal Corporation (GHMC)",
            "jurisdiction": "GHMC municipal jurisdiction; local zone not verified",
            "officer_title": "Commissioner, GHMC",
            "to": ["commissioner-ghmc@gov.in"],
            "cc": [],
            "phone": "040-23224564",
            "portal": "https://www.ghmc.gov.in/",
            "source_url": "https://www.telangana.gov.in/departments/municipal-administration-urban-development/",
            "match_method": "GPS reverse-geocoded address explicitly identifies GHMC; no local zone was confidently matched",
        }

    if state_upper and state_upper not in {"KARNATAKA", "KA"}:
        return None

    in_bagalkote = any("BAGALKOT" in value for value in (city_upper, district_upper, address_upper))
    if not in_bagalkote:
        return None

    # National Highway detection
    if any(tag in address_upper for tag in ["NH ", "NH-", "NATIONAL HIGHWAY"]):
        return AUTHORITIES["nhai"]

    # State Highway / PWD detection
    if any(tag in address_upper for tag in ["SH ", "SH-", "STATE HIGHWAY", "BYPASS", "RING ROAD"]):
        return AUTHORITIES["pwd"]

    # Bagalkote contacts are for the city council only. A district-only match
    # is not enough to guess the responsible local authority.
    if "BAGALKOT" in city_upper or "BAGALKOT" in address_upper:
        return AUTHORITIES["municipal"]
    return None


if __name__ == "__main__":
    print("Navanagar:", route_complaint("Navanagara, Bagalkote, Karnataka")["department"])
    print("NH-50:", route_complaint("NH-50, Bagalkote, Karnataka")["department"])
    print("SH-20:", route_complaint("SH-20 Bypass Road, Bagalkote")["department"])
