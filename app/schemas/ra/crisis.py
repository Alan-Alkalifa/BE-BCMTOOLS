"""Events on the location map and the event playbook."""

from datetime import datetime
from decimal import Decimal
from typing import Annotated, Literal

from pydantic import Field, model_validator

from ...models.ra import CRISIS_MAX_RADIUS_M, CRISIS_TYPES, PLAYBOOK_PHASES
from .types import Latitude, Long, Longitude, Schema, text

HazardCode = text(8, min_length=1)
Radius = Annotated[int, Field(ge=50, le=CRISIS_MAX_RADIUS_M)]


class CrisisUpdate(Schema):
    """Fields omitted from the body are left unchanged. The point is a location (its pin is
    used) or explicit coordinates; coordinates win when both are sent."""

    hazard_code: HazardCode = None
    location_id: int | None = None
    latitude: Latitude | None = None
    longitude: Longitude | None = None
    radius_m: Radius = None
    started_at: datetime = None
    description: Long | None = None
    # The update (required on PUT, checked when saving): what is happening now, or why it
    # changed, kept in the history. On declaring: an optional note.
    note: Long | None = None

    @model_validator(mode="after")
    def _pair(self):
        if (self.latitude is None) != (self.longitude is None):
            raise ValueError("Send both latitude and longitude, or neither.")
        return self


class CrisisCreate(CrisisUpdate):
    hazard_code: HazardCode
    radius_m: Radius = 1000
    started_at: datetime | None = None
    # Declared from a BMKG earthquake on the building map (services/ra/bmkg.py).
    earthquake_id: int | None = None
    # Declared from the Disaster or Incident menu: the hazard must be of that type.
    type: Literal[CRISIS_TYPES] | None = None


class HazardTypesIn(Schema):
    """Administration > Sites configuration > Disaster or incident: hazard code -> type."""

    types: dict[str, Literal[CRISIS_TYPES]]


class BmkgSettingsIn(Schema):
    """Sites configuration > Earthquakes: BMKG's feed on or off, and the minimum magnitude kept (or
    felt by people). How near a building must be follows each earthquake's magnitude."""

    enabled: bool = True
    min_magnitude: Decimal = Field(default=Decimal("5.0"), max_digits=3, decimal_places=1)


class CrisisNoteIn(Schema):
    note: text(20_000, min_length=1)


class CrisisCloseIn(Schema):
    note: Long | None = None


class DecisionIn(Schema):
    """Approving a building or a disaster someone else asked for; the note is optional."""

    note: Long | None = None


class RejectIn(Schema):
    """Rejecting one: say why, so the requester can fix it."""

    note: text(20_000, min_length=1)


class PlaybookStepIn(Schema):
    phase: Literal[PLAYBOOK_PHASES]
    text: text(2_000, min_length=1)


class PlaybookIn(Schema):
    steps: Annotated[list[PlaybookStepIn], Field(max_length=60)]


class DibiSettingsIn(Schema):
    """RA configuration > API settings: BNPB's DIBI read on schedule or not, every how many
    days, the last how many years, and the RA hazard each DIBI category counts for (None: no
    hazard)."""

    enabled: bool = True
    every_days: int = 7
    years: int = 10
    hazards: dict[str, str | None] = Field(default_factory=dict, max_length=100)


class OutbreakSettingsIn(Schema):
    """RA configuration > API settings: WHO's outbreak news read daily or not, and the RA
    hazard it counts for."""

    enabled: bool = True
    hazard_code: text(8, min_length=1) = "H11"


class AirQualitySettingsIn(Schema):
    """RA configuration > API settings: OpenAQ read or not, the RA hazard its unhealthy days
    count for, the daily PM2.5 average above which a day counts, and every how many days a
    building is read again."""

    enabled: bool = True
    hazard_code: text(8, min_length=1) = "H10"
    threshold: float = 55.4
    every_days: int = 7


class WaqiSettingsIn(Schema):
    """RA configuration > API settings: the area around a WAQI station, in km, and the AQI
    from which a building inside it counts as affected."""

    radius_km: float = Field(5.0, ge=0.5, le=50)
    threshold: int = Field(101, ge=1, le=500)


class GdeltSettingsIn(Schema):
    """RA configuration > API settings: GDELT's news on or off, the radius around an
    incident news place on the building map (km; the map has incident news only), how often each
    city's history is read again (days),
    GDELT's themes per hazard for the map and the keywords per hazard for the history (checked
    when saving)."""

    enabled: bool = True
    incident_radius_km: float = Field(2.0, ge=0.2, le=50)
    every_days: int = Field(1, ge=1, le=30)
    themes: dict[str, list[str]] = Field(default_factory=dict, max_length=40)
    keywords: dict[str, list[str]] = Field(default_factory=dict, max_length=40)


class MediacloudCollectionIn(Schema):
    id: int = Field(ge=1)
    name: text(255) | None = None


class MediacloudSettingsIn(Schema):
    """RA configuration > API settings: Media Cloud's news archive on or off, how often each
    city and incident hazard is read again (days) and the collection ids searched (none: every
    source, Indonesian language)."""

    enabled: bool = True
    every_days: int = Field(1, ge=1, le=30)
    collections: list[MediacloudCollectionIn] = Field(default_factory=list, max_length=20)


class FirmsSettingsIn(Schema):
    """RA configuration > API settings: NASA FIRMS's fire hotspots on or off, the radius
    around a building (km), the RA hazard the history counts for, the map's near-real-time
    sources, the lowest confidence kept (low, nominal, high) and how often each building's
    history is read again (days). Checked when saving."""

    enabled: bool = True
    radius_km: float = Field(5.0, ge=0.5, le=50)
    hazard_code: text(8, min_length=1) = "H09"
    sources: list[text(32, min_length=1)] = Field(default_factory=list, max_length=4)
    confidence: text(8, min_length=1) = "nominal"
    every_days: int = Field(1, ge=1, le=30)


class GdacsSettingsIn(Schema):
    """RA configuration > API settings: GDACS's disaster alerts on or off, the radius
    around an alert (km), the event types shown on the map and the hazard page, and the RA
    hazard each GDACS event type counts for (null: none)."""

    enabled: bool = True
    radius_km: float = Field(100.0, ge=5, le=500)
    types: list[text(4, min_length=1)] = Field(
        default_factory=lambda: ["EQ", "TC", "FL", "VO", "DR", "WF"], max_length=10
    )
    hazards: dict[str, str | None] = Field(default_factory=dict, max_length=10)


class SitesEventsSettingsIn(Schema):
    """RA configuration > API settings > Disasters and incidents from Sites: read or not, and
    every how many minutes (the reminders run, every 30 minutes, reads when due)."""

    enabled: bool = True
    every_minutes: int = Field(30, ge=30, le=1440)


class NearbyEmergencySettingsIn(Schema):
    """Sites configuration > Nearby emergency places: the OpenStreetMap lookup on or off, how
    far from a building's pin it looks (km) and how many places of each kind it gives."""

    enabled: bool = True
    radius_km: float = Field(5.0, ge=1, le=25)
    per_kind: int = Field(3, ge=1, le=10)
    # The night read of every city's places (left out: unchanged).
    night_enabled: bool | None = None
    night_credits: int | None = Field(None, ge=0, le=3000)
    urgent_credits: int | None = Field(None, ge=0, le=3000)
    refresh_days: int | None = Field(None, ge=7, le=365)


class WeatherSettingsIn(Schema):
    """RA configuration > API settings: BMKG's weather warnings read or not, and the RA hazard
    their history counts for."""

    enabled: bool = True
    hazard_code: text(8, min_length=1) = "H06"


class HazardLinkIn(Schema):
    """Data sources: one row, a source's value and the hazard it counts as."""

    value: str = Field(min_length=1, max_length=128)
    hazard_code: str = Field(min_length=1, max_length=8)


class HazardLinksIn(Schema):
    """Data sources: the rows of every source at once. A BNPB category or GDACS event type left
    out counts as no hazard; every feed is sent."""

    bnpb: list[HazardLinkIn] = Field(max_length=200)
    gdacs: list[HazardLinkIn] = Field(max_length=10)
    bmkg: list[HazardLinkIn] = Field(max_length=2)
    firms: list[HazardLinkIn] = Field(max_length=1)
    who: list[HazardLinkIn] = Field(max_length=1)
    openaq: list[HazardLinkIn] = Field(max_length=1)


class HazardTypeIn(Schema):
    """RA configuration > Hazards: one hazard's type, disaster or incident (live). The values
    are CRISIS_TYPES', spelled out so mypy reads them."""

    type: Literal["disaster", "incident"]
