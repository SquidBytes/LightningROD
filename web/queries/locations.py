"""Location resolution service for EV charging sessions.

Finds or creates EVLocationLookup entries based on GPS coordinates,
address strings, and Home Assistant signals. Used by HA ingestion,
CSV import, and manual session creation.
"""

import math
import re
from dataclasses import dataclass
from difflib import SequenceMatcher

from sqlalchemy import or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from db.models.charging_session import EVChargingSession
from db.models.reference import (
    AppSettings,
    EVChargerStall,
    EVLocationGPSAlias,
    EVLocationLookup,
)
from web.queries.settings import resolve_network
from web.services.source_system import SourceSystem

# Maximum distance (meters) for geo-proximity matching
LOCATION_MATCH_RADIUS_M = 100

# Stall charger_type vocabulary is fixed by the settings UI, unlike the free-form
# strings arriving from Home Assistant that _normalize_charge_type handles.
_STALL_CHARGE_TYPE = {"L1": "AC", "L2": "AC", "DCFC": "DC"}

# Earth radius in meters for Haversine
_EARTH_RADIUS_M = 6_371_000

# Address abbreviation expansions (applied as whole-word replacements)
_ADDRESS_ABBREVIATIONS = {
    "st": "street",
    "ave": "avenue",
    "blvd": "boulevard",
    "dr": "drive",
    "rd": "road",
    "ln": "lane",
    "ct": "court",
    "pl": "place",
    "cir": "circle",
    "pkwy": "parkway",
    "hwy": "highway",
}


def haversine_meters(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Return the great-circle distance in meters between two GPS points.

    Uses the standard Haversine formula with the math stdlib.
    """
    lat1_r, lon1_r = math.radians(lat1), math.radians(lon1)
    lat2_r, lon2_r = math.radians(lat2), math.radians(lon2)

    dlat = lat2_r - lat1_r
    dlon = lon2_r - lon1_r

    a = math.sin(dlat / 2) ** 2 + math.cos(lat1_r) * math.cos(lat2_r) * math.sin(dlon / 2) ** 2
    c = 2 * math.atan2(math.sqrt(a), math.sqrt(1 - a))

    return _EARTH_RADIUS_M * c


def normalize_address(addr: str | None) -> str | None:
    """Normalize an address string for comparison.

    Lowercases, collapses whitespace, expands common abbreviations.
    Returns None if input is None or empty/whitespace.
    """
    if not addr or not addr.strip():
        return None

    result = addr.lower().strip()
    # Collapse multiple whitespace to single space
    result = re.sub(r"\s+", " ", result)

    # Expand abbreviations as whole words
    words = result.split()
    expanded = []
    for word in words:
        # Strip trailing punctuation for matching, preserve it
        clean = word.rstrip(".,;:")
        suffix = word[len(clean):]
        expanded.append(_ADDRESS_ABBREVIATIONS.get(clean, clean) + suffix)
    result = " ".join(expanded)

    return result


def _infer_location_type(
    location_data: dict, network_name: str | None
) -> str:
    """Infer location type from HA signals.

    Returns "home" if location name is "SAVED" (or empty), id is "0",
    and network is "UNKNOWN" or absent. Returns "public" otherwise.
    """
    name = str(location_data.get("location_name", "") or "").strip().upper()
    loc_id = str(location_data.get("location_id", "") or "").strip()
    net = (network_name or "").strip().upper()

    is_saved_or_empty = name in ("SAVED", "")
    is_id_zero = loc_id == "0"
    is_unknown_network = net in ("UNKNOWN", "")

    if is_saved_or_empty and is_id_zero and is_unknown_network:
        return "home"
    return "public"


def _find_geo_match(
    locations: list[EVLocationLookup], latitude: float, longitude: float
) -> EVLocationLookup | None:
    """Find the first location within LOCATION_MATCH_RADIUS_M of the given coordinates."""
    for loc in locations:
        if loc.latitude is not None and loc.longitude is not None:
            dist = haversine_meters(
                loc.latitude, loc.longitude,
                latitude, longitude,
            )
            if dist <= LOCATION_MATCH_RADIUS_M:
                return loc
    return None


def _find_address_match(
    locations: list[EVLocationLookup], address: str
) -> EVLocationLookup | None:
    """Find the first location whose normalized address matches."""
    norm_incoming = normalize_address(address)
    if not norm_incoming:
        return None
    for loc in locations:
        if loc.address and normalize_address(loc.address) == norm_incoming:
            return loc
    return None


def _names_similar(name_a: str | None, name_b: str | None, threshold: float = 0.5) -> bool:
    """Check if two location/network names are similar enough for auto-association.

    Uses SequenceMatcher ratio. Returns True if either name is None/empty
    (permissive when data is missing) or if similarity >= threshold.
    """
    if not name_a or not name_b:
        return True  # Missing names are not evidence of difference
    a = name_a.lower().strip()
    b = name_b.lower().strip()
    if a == b:
        return True
    return SequenceMatcher(None, a, b).ratio() >= threshold


async def _find_gps_alias_match(
    db: AsyncSession, latitude: float, longitude: float
) -> EVLocationGPSAlias | None:
    """Find a GPS alias within LOCATION_MATCH_RADIUS_M of the given coordinates."""
    result = await db.execute(select(EVLocationGPSAlias))
    aliases = result.scalars().all()
    for alias in aliases:
        dist = haversine_meters(
            alias.latitude, alias.longitude,
            latitude, longitude,
        )
        if dist <= LOCATION_MATCH_RADIUS_M:
            return alias
    return None


def _find_all_geo_matches(
    locations: list[EVLocationLookup], latitude: float, longitude: float
) -> list[tuple[EVLocationLookup, float]]:
    """Find all locations within LOCATION_MATCH_RADIUS_M, sorted by distance (closest first).

    Returns list of (location, distance_meters) tuples.
    """
    matches = []
    for loc in locations:
        if loc.latitude is not None and loc.longitude is not None:
            dist = haversine_meters(
                loc.latitude, loc.longitude,
                latitude, longitude,
            )
            if dist <= LOCATION_MATCH_RADIUS_M:
                matches.append((loc, dist))
    matches.sort(key=lambda m: m[1])
    return matches


async def resolve_location(
    db: AsyncSession,
    latitude: float | None = None,
    longitude: float | None = None,
    address: str | None = None,
    network_id: int | None = None,
    network_name: str | None = None,
    location_name: str | None = None,
    location_type: str | None = None,
    address_dict: dict | None = None,
    source_system: str = SourceSystem.HA_FORDPASS,
    _location_data: dict | None = None,
    _network_name_raw: str | None = None,
) -> int | None:
    """Resolve an incoming location to an EVLocationLookup ID.

    Resolution priority:
    1. Geo-proximity match (within 100m) if lat/lon provided
    2. Normalized address string match as fallback
    3. Auto-create new unverified location if no match

    Parameters:
        db: async database session
        latitude/longitude: GPS coordinates
        address: street address string
        network_id: explicit network ID (takes priority)
        network_name: network name for lookup/auto-create
        location_name: name for the location
        location_type: explicit type override
        address_dict: dict with city/state/country from HA
        source_system: origin identifier (default "ha_fordpass")
        _location_data: raw HA location dict for home detection
        _network_name_raw: raw network name from HA for home detection
    """
    if latitude is None and longitude is None and not address:
        return None

    # Load all locations for matching
    result = await db.execute(select(EVLocationLookup))
    all_locations = list(result.scalars().all())

    matched = None

    # Step 0: Check GPS aliases first (location memory from prior merges)
    if latitude is not None and longitude is not None:
        alias_match = await _find_gps_alias_match(db, latitude, longitude)
        if alias_match:
            return alias_match.location_id

    # 1. Geo-proximity match with verified preference
    if latitude is not None and longitude is not None:
        geo_matches = _find_all_geo_matches(all_locations, latitude, longitude)
        for loc, _ in geo_matches:
            if loc.is_verified:
                if _names_similar(location_name, loc.location_name):
                    matched = loc
                    break
                else:
                    continue  # Verified but name differs significantly -- skip
            else:
                matched = loc  # Unverified -- accept any GPS match (existing behavior)
                break

    # 2. Address fallback
    if matched is None and address:
        matched = _find_address_match(all_locations, address)

    # 3. Handle match
    if matched is not None:
        # Protect user-edited locations
        if matched.source_system == SourceSystem.MANUAL:
            return matched.id

        # Enrich: fill NULL fields without overwriting existing values
        if address and matched.address is None:
            matched.address = address
        if latitude is not None and matched.latitude is None:
            matched.latitude = latitude
        if longitude is not None and matched.longitude is None:
            matched.longitude = longitude
        if location_name and matched.location_name is None:
            matched.location_name = location_name
        if network_id and matched.network_id is None:
            matched.network_id = network_id

        await db.flush()
        return matched.id

    # 4. No match -- create new location

    # Determine network_id for new location
    resolved_network_id = network_id
    if not resolved_network_id and network_name:
        if network_name.strip().upper() == "UNKNOWN":
            resolved_network_id = None
        else:
            resolved_network_id = await resolve_network(db, network_name=network_name)

    # Determine location type
    resolved_type = location_type
    if not resolved_type and _location_data:
        resolved_type = _infer_location_type(_location_data, _network_name_raw)

    # Home detection via AppSettings
    if resolved_type == "home":
        home_lat = await _get_setting(db, "home_latitude")
        home_lon = await _get_setting(db, "home_longitude")
        home_name = await _get_setting(db, "home_location_name")

        if home_lat and home_lon:
            h_lat, h_lon = float(home_lat), float(home_lon)
            # Check if any existing location matches home coords
            home_match = _find_geo_match(all_locations, h_lat, h_lon)
            if home_match:
                return home_match.id

            # Create at home coordinates
            new_loc = EVLocationLookup(
                location_name=home_name or "Home",
                latitude=h_lat,
                longitude=h_lon,
                address=address,
                location_type="home",
                network_id=None,
                is_verified=False,
                source_system=source_system,
            )
            db.add(new_loc)
            await db.flush()
            return new_loc.id

    # Auto-create location name
    resolved_name = location_name
    if not resolved_name and address_dict:
        resolved_name = address_dict.get("city")
    if not resolved_name and address:
        resolved_name = address
    if not resolved_name:
        resolved_name = "Unknown Location"

    new_loc = EVLocationLookup(
        location_name=resolved_name,
        latitude=latitude,
        longitude=longitude,
        address=address,
        location_type=resolved_type or "public",
        network_id=resolved_network_id,
        is_verified=False,
        source_system=source_system,
    )
    db.add(new_loc)
    await db.flush()
    return new_loc.id


async def get_location_network_id(
    db: AsyncSession, location_id: int | None
) -> int | None:
    """Return the network_id of the given location, or None if unset/missing."""
    if not location_id:
        return None
    result = await db.execute(
        select(EVLocationLookup.network_id).where(EVLocationLookup.id == location_id)
    )
    return result.scalar_one_or_none()


async def inherit_network_from_location(
    db: AsyncSession,
    network_id: int | None,
    location_id: int | None,
) -> int | None:
    """Return network_id, inheriting from the location when unset and a location resolves.

    No-op when network_id is already set or no location_id is available.
    """
    if network_id is not None or not location_id:
        return network_id
    return await get_location_network_id(db, location_id)


async def relabel_sessions(
    db: AsyncSession, loc: EVLocationLookup, *, replaced_network_id: int | None
) -> None:
    """Copy a location's name and network onto the sessions linked to it.

    Only sessions with no network, or still on `replaced_network_id`, change network.
    """
    linked = EVChargingSession.location_id == loc.id
    await db.execute(
        update(EVChargingSession).where(linked).values(location_name=loc.location_name)
    )
    if loc.network_id is None:
        return
    inherited = or_(
        EVChargingSession.network_id.is_(None),
        EVChargingSession.network_id == replaced_network_id,
    )
    await db.execute(
        update(EVChargingSession)
        .where(linked, inherited)
        .values(network_id=loc.network_id)
    )


@dataclass(frozen=True)
class LocationDefaults:
    """The curated values a resolved location contributes to a session."""

    location_name: str | None = None
    location_type: str | None = None
    network_id: int | None = None
    stall_id: int | None = None
    evse_voltage: float | None = None
    evse_amperage: float | None = None
    charger_rated_kw: float | None = None
    charge_type: str | None = None


async def _default_stall(
    db: AsyncSession, location_id: int
) -> EVChargerStall | None:
    """The stall flagged default, or the only stall when a location has one."""
    result = await db.execute(
        select(EVChargerStall)
        .where(EVChargerStall.location_id == location_id)
        .order_by(EVChargerStall.stall_label)
    )
    stalls = list(result.scalars().all())
    for stall in stalls:
        if stall.is_default:
            return stall
    return stalls[0] if len(stalls) == 1 else None


async def get_location_defaults(
    db: AsyncSession, location_id: int | None
) -> LocationDefaults:
    """Return what a resolved location contributes to a charging session.

    Sessions record the location the user approved, not the name the vehicle
    reported, so renaming a location in the vehicle cannot retag records.
    """
    if not location_id:
        return LocationDefaults()

    result = await db.execute(
        select(EVLocationLookup).where(EVLocationLookup.id == location_id)
    )
    loc = result.scalar_one_or_none()
    if loc is None:
        return LocationDefaults()

    stall = await _default_stall(db, location_id)
    return LocationDefaults(
        location_name=loc.location_name,
        location_type=loc.location_type,
        network_id=loc.network_id,
        stall_id=stall.id if stall else None,
        evse_voltage=stall.voltage if stall else None,
        evse_amperage=stall.amperage if stall else None,
        charger_rated_kw=stall.rated_kw if stall else None,
        charge_type=(
            _STALL_CHARGE_TYPE.get(stall.charger_type)
            if stall and stall.charger_type
            else None
        ),
    )


async def _get_setting(db: AsyncSession, key: str) -> str | None:
    """Get a single app setting value."""
    result = await db.execute(
        select(AppSettings.value).where(AppSettings.key == key)
    )
    return result.scalar_one_or_none()
