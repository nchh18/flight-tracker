"""Validate every marketing carrier in a WhentoFly route result."""

import re

from fare_source import airline_excluded


# WhentoFly gives a lead airline and, when available, the flight numbers
# in each direction. Resolve their prefixes locally without extra lookups.
# New codes need a name here before they can pass the configured exclusions.
_NAMES = {
    "SQ": "Singapore Airlines", "MH": "Malaysia Airlines", "TG": "Thai Airways",
    "VN": "Vietnam Airlines", "GA": "Garuda Indonesia", "PR": "Philippine Airlines",
    "BI": "Royal Brunei Airlines", "PG": "Bangkok Airways", "CX": "Cathay Pacific",
    "CI": "China Airlines", "BR": "EVA Air", "JX": "STARLUX Airlines",
    "CA": "Air China", "CZ": "China Southern Airlines", "MU": "China Eastern Airlines",
    "ZH": "Shenzhen Airlines", "SC": "Shandong Airlines", "HU": "Hainan Airlines",
    "3U": "Sichuan Airlines", "MF": "Xiamen Airlines", "JL": "Japan Airlines",
    "NH": "All Nippon Airways", "KE": "Korean Air", "OZ": "Asiana Airlines",
    "QF": "Qantas", "NZ": "Air New Zealand", "VA": "Virgin Australia", "FJ": "Fiji Airways",
    "UA": "United Airlines", "AA": "American Airlines", "DL": "Delta Air Lines", "AC": "Air Canada",
    "AI": "Air India", "UL": "SriLankan Airlines", "EK": "Emirates",
    "EY": "Etihad Airways", "QR": "Qatar Airways", "GF": "Gulf Air",
    "WY": "Oman Air", "SV": "Saudia", "TK": "Turkish Airlines",
    "LH": "Lufthansa", "DE": "Condor", "EN": "Air Dolomiti", "VL": "Lufthansa City Airlines",
    "LX": "SWISS", "OS": "Austrian Airlines", "SN": "Brussels Airlines", "LG": "Luxair",
    "BA": "British Airways", "KL": "KLM", "AF": "Air France", "AY": "Finnair",
    "SK": "Scandinavian Airlines", "FI": "Icelandair", "IB": "Iberia", "UX": "Air Europa",
    "TP": "TAP Air Portugal", "AZ": "ITA Airways", "LO": "LOT Polish Airlines",
    "A3": "Aegean Airlines", "OU": "Croatia Airlines",
    # Resolve low-cost brands too, so exclusions follow config.toml.
    "TR": "Scoot", "AK": "AirAsia", "FD": "Thai AirAsia", "QZ": "Indonesia AirAsia",
    "D7": "AirAsia X", "XJ": "Thai AirAsia X", "Z2": "Philippines AirAsia",
    "JQ": "Jetstar", "GK": "Jetstar Japan", "VJ": "Vietjet Air", "VZ": "Thai Vietjet",
    "5J": "Cebu Pacific", "JT": "Lion Air", "SL": "Thai Lion Air", "QG": "Citilink",
    "IU": "Super Air Jet", "DD": "Nok Air", "VU": "Vietravel Airlines",
    "ZG": "ZIPAIR", "MM": "Peach", "9C": "Spring Airlines", "IJ": "Spring Japan",
    "UO": "HK Express", "IT": "Tigerair Taiwan", "7C": "Jeju Air", "LJ": "Jin Air",
    "TW": "T'way Air", "BX": "Air Busan", "RS": "Air Seoul", "ZE": "Eastar Jet",
    "6E": "IndiGo", "IX": "Air India Express", "SG": "SpiceJet", "QP": "Akasa Air",
    "FZ": "flydubai", "G9": "Air Arabia", "XY": "flynas", "FR": "Ryanair",
    "U2": "easyJet", "W6": "Wizz Air", "VY": "Vueling", "HV": "Transavia",
    "TO": "Transavia France", "EW": "Eurowings", "V7": "Volotea", "DY": "Norwegian",
    "PC": "Pegasus", "VF": "AJet", "LS": "Jet2", "OG": "PLAY", "N0": "Norse Atlantic",
    "BF": "French bee", "LL": "LEVEL",
}
_ALIASES = {
    "NH": ("ANA",), "JL": ("JAL",), "TG": ("THAI", "Thai Airways International"),
    "LX": ("Swiss International Air Lines",), "KL": ("KLM Royal Dutch Airlines",),
    "SK": ("SAS",), "EY": ("Etihad",), "UO": ("Hong Kong Express",),
    "CZ": ("China Southern",), "MU": ("China Eastern",), "HU": ("Hainan",),
    "ZH": ("Shenzhen",), "SC": ("Shandong",), "BI": ("Royal Brunei",),
    "OS": ("Austrian",), "OU": ("Croatia",), "LO": ("LOT",), "MF": ("XiamenAir",),
}
_NUMBER = re.compile(r"([A-Z0-9]{2})[ -]?[0-9]{1,4}[A-Z]?", re.ASCII | re.I)


def carriers(row: dict, cfg: dict, returning: bool) -> str | None:
    """Require one known marketing flight per segment, including the return."""
    if not isinstance(row, dict):
        return None
    codes = {}
    directions = ("", "return_") if returning else ("",)
    for prefix in directions:
        stops, numbers = row.get(prefix + "transfers"), row.get(prefix + "flight_numbers")
        if type(stops) is not int or stops < 0 or not isinstance(numbers, list) or len(numbers) != stops + 1:
            return None
        for number in numbers:
            match = _NUMBER.fullmatch(number.strip()) if isinstance(number, str) else None
            if not match or (code := match[1].upper()) not in _NAMES:
                return None
            codes[code] = _NAMES[code]

    lead, name = row.get("airline"), row.get("airline_name")
    if not isinstance(lead, str) or (name is not None and not isinstance(name, str)):
        return None
    reported = {lead.strip().casefold()}
    if name:
        reported.add(name.strip().casefold())
    consistent = False
    for code, label in codes.items():
        labels = (code, label, *_ALIASES.get(code, ()))
        if airline_excluded(cfg, ", ".join(labels)):
            return None
        if reported.issubset(s.casefold() for s in labels):
            consistent = True
    return ", ".join(codes.values()) if consistent else None
