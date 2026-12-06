"""Country code and name matching for the country-level world map.

``map_type: choropleth_country`` draws a world map from a column of country
codes or names with Plotly's own country geometry, so no GeoJSON is needed.
Plotly's ``locationmode="ISO-3"`` is what draws; the matching lives here
because Plotly resolves locations in the browser and never says which ones it
dropped. Resolving them server-side first is what lets the viewer list the
values a map could not place.

No dependency: the ISO 3166-1 table (alpha-3, alpha-2, English short name) and
a handful of common aliases are embedded below.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable
from typing import Any

#: How a ``locations_column`` is read.
LOCATION_MODES: tuple[str, ...] = ("iso3", "iso2", "country_names")

#: ``ISO3|ISO2|English short name``, one country per line.
_COUNTRIES = """
AFG|AF|Afghanistan
ALA|AX|Aland Islands
ALB|AL|Albania
DZA|DZ|Algeria
ASM|AS|American Samoa
AND|AD|Andorra
AGO|AO|Angola
AIA|AI|Anguilla
ATA|AQ|Antarctica
ATG|AG|Antigua and Barbuda
ARG|AR|Argentina
ARM|AM|Armenia
ABW|AW|Aruba
AUS|AU|Australia
AUT|AT|Austria
AZE|AZ|Azerbaijan
BHS|BS|Bahamas
BHR|BH|Bahrain
BGD|BD|Bangladesh
BRB|BB|Barbados
BLR|BY|Belarus
BEL|BE|Belgium
BLZ|BZ|Belize
BEN|BJ|Benin
BMU|BM|Bermuda
BTN|BT|Bhutan
BOL|BO|Bolivia
BES|BQ|Bonaire, Sint Eustatius and Saba
BIH|BA|Bosnia and Herzegovina
BWA|BW|Botswana
BVT|BV|Bouvet Island
BRA|BR|Brazil
IOT|IO|British Indian Ocean Territory
BRN|BN|Brunei
BGR|BG|Bulgaria
BFA|BF|Burkina Faso
BDI|BI|Burundi
CPV|CV|Cabo Verde
KHM|KH|Cambodia
CMR|CM|Cameroon
CAN|CA|Canada
CYM|KY|Cayman Islands
CAF|CF|Central African Republic
TCD|TD|Chad
CHL|CL|Chile
CHN|CN|China
CXR|CX|Christmas Island
CCK|CC|Cocos (Keeling) Islands
COL|CO|Colombia
COM|KM|Comoros
COG|CG|Congo
COD|CD|Democratic Republic of the Congo
COK|CK|Cook Islands
CRI|CR|Costa Rica
CIV|CI|Cote d'Ivoire
HRV|HR|Croatia
CUB|CU|Cuba
CUW|CW|Curacao
CYP|CY|Cyprus
CZE|CZ|Czechia
DNK|DK|Denmark
DJI|DJ|Djibouti
DMA|DM|Dominica
DOM|DO|Dominican Republic
ECU|EC|Ecuador
EGY|EG|Egypt
SLV|SV|El Salvador
GNQ|GQ|Equatorial Guinea
ERI|ER|Eritrea
EST|EE|Estonia
SWZ|SZ|Eswatini
ETH|ET|Ethiopia
FLK|FK|Falkland Islands
FRO|FO|Faroe Islands
FJI|FJ|Fiji
FIN|FI|Finland
FRA|FR|France
GUF|GF|French Guiana
PYF|PF|French Polynesia
ATF|TF|French Southern Territories
GAB|GA|Gabon
GMB|GM|Gambia
GEO|GE|Georgia
DEU|DE|Germany
GHA|GH|Ghana
GIB|GI|Gibraltar
GRC|GR|Greece
GRL|GL|Greenland
GRD|GD|Grenada
GLP|GP|Guadeloupe
GUM|GU|Guam
GTM|GT|Guatemala
GGY|GG|Guernsey
GIN|GN|Guinea
GNB|GW|Guinea-Bissau
GUY|GY|Guyana
HTI|HT|Haiti
HMD|HM|Heard Island and McDonald Islands
VAT|VA|Vatican City
HND|HN|Honduras
HKG|HK|Hong Kong
HUN|HU|Hungary
ISL|IS|Iceland
IND|IN|India
IDN|ID|Indonesia
IRN|IR|Iran
IRQ|IQ|Iraq
IRL|IE|Ireland
IMN|IM|Isle of Man
ISR|IL|Israel
ITA|IT|Italy
JAM|JM|Jamaica
JPN|JP|Japan
JEY|JE|Jersey
JOR|JO|Jordan
KAZ|KZ|Kazakhstan
KEN|KE|Kenya
KIR|KI|Kiribati
PRK|KP|North Korea
KOR|KR|South Korea
XKX|XK|Kosovo
KWT|KW|Kuwait
KGZ|KG|Kyrgyzstan
LAO|LA|Laos
LVA|LV|Latvia
LBN|LB|Lebanon
LSO|LS|Lesotho
LBR|LR|Liberia
LBY|LY|Libya
LIE|LI|Liechtenstein
LTU|LT|Lithuania
LUX|LU|Luxembourg
MAC|MO|Macao
MDG|MG|Madagascar
MWI|MW|Malawi
MYS|MY|Malaysia
MDV|MV|Maldives
MLI|ML|Mali
MLT|MT|Malta
MHL|MH|Marshall Islands
MTQ|MQ|Martinique
MRT|MR|Mauritania
MUS|MU|Mauritius
MYT|YT|Mayotte
MEX|MX|Mexico
FSM|FM|Micronesia
MDA|MD|Moldova
MCO|MC|Monaco
MNG|MN|Mongolia
MNE|ME|Montenegro
MSR|MS|Montserrat
MAR|MA|Morocco
MOZ|MZ|Mozambique
MMR|MM|Myanmar
NAM|NA|Namibia
NRU|NR|Nauru
NPL|NP|Nepal
NLD|NL|Netherlands
NCL|NC|New Caledonia
NZL|NZ|New Zealand
NIC|NI|Nicaragua
NER|NE|Niger
NGA|NG|Nigeria
NIU|NU|Niue
NFK|NF|Norfolk Island
MKD|MK|North Macedonia
MNP|MP|Northern Mariana Islands
NOR|NO|Norway
OMN|OM|Oman
PAK|PK|Pakistan
PLW|PW|Palau
PSE|PS|Palestine
PAN|PA|Panama
PNG|PG|Papua New Guinea
PRY|PY|Paraguay
PER|PE|Peru
PHL|PH|Philippines
PCN|PN|Pitcairn
POL|PL|Poland
PRT|PT|Portugal
PRI|PR|Puerto Rico
QAT|QA|Qatar
REU|RE|Reunion
ROU|RO|Romania
RUS|RU|Russia
RWA|RW|Rwanda
BLM|BL|Saint Barthelemy
SHN|SH|Saint Helena
KNA|KN|Saint Kitts and Nevis
LCA|LC|Saint Lucia
MAF|MF|Saint Martin
SPM|PM|Saint Pierre and Miquelon
VCT|VC|Saint Vincent and the Grenadines
WSM|WS|Samoa
SMR|SM|San Marino
STP|ST|Sao Tome and Principe
SAU|SA|Saudi Arabia
SEN|SN|Senegal
SRB|RS|Serbia
SYC|SC|Seychelles
SLE|SL|Sierra Leone
SGP|SG|Singapore
SXM|SX|Sint Maarten
SVK|SK|Slovakia
SVN|SI|Slovenia
SLB|SB|Solomon Islands
SOM|SO|Somalia
ZAF|ZA|South Africa
SGS|GS|South Georgia and the South Sandwich Islands
SSD|SS|South Sudan
ESP|ES|Spain
LKA|LK|Sri Lanka
SDN|SD|Sudan
SUR|SR|Suriname
SJM|SJ|Svalbard and Jan Mayen
SWE|SE|Sweden
CHE|CH|Switzerland
SYR|SY|Syria
TWN|TW|Taiwan
TJK|TJ|Tajikistan
TZA|TZ|Tanzania
THA|TH|Thailand
TLS|TL|Timor-Leste
TGO|TG|Togo
TKL|TK|Tokelau
TON|TO|Tonga
TTO|TT|Trinidad and Tobago
TUN|TN|Tunisia
TUR|TR|Turkey
TKM|TM|Turkmenistan
TCA|TC|Turks and Caicos Islands
TUV|TV|Tuvalu
UGA|UG|Uganda
UKR|UA|Ukraine
ARE|AE|United Arab Emirates
GBR|GB|United Kingdom
USA|US|United States
UMI|UM|United States Minor Outlying Islands
URY|UY|Uruguay
UZB|UZ|Uzbekistan
VUT|VU|Vanuatu
VEN|VE|Venezuela
VNM|VN|Vietnam
VGB|VG|British Virgin Islands
VIR|VI|United States Virgin Islands
WLF|WF|Wallis and Futuna
ESH|EH|Western Sahara
YEM|YE|Yemen
ZMB|ZM|Zambia
ZWE|ZW|Zimbabwe
"""

#: Spellings that are not a country's short name, as ``alias|ISO3``. Matching
#: is case, accent and punctuation insensitive (see :func:`_key`), so only
#: genuinely different words belong here.
_ALIASES = """
United States of America|USA
America|USA
UK|GBR
U.K.|GBR
Great Britain|GBR
Britain|GBR
England|GBR
Scotland|GBR
Wales|GBR
Northern Ireland|GBR
United Kingdom of Great Britain and Northern Ireland|GBR
Russian Federation|RUS
Korea|KOR
Republic of Korea|KOR
Korea, Republic of|KOR
Korea (South)|KOR
Democratic People's Republic of Korea|PRK
Korea, Democratic People's Republic of|PRK
Korea (North)|PRK
Czech Republic|CZE
Viet Nam|VNM
Lao PDR|LAO
Lao People's Democratic Republic|LAO
Iran, Islamic Republic of|IRN
Islamic Republic of Iran|IRN
Syrian Arab Republic|SYR
Bolivia, Plurinational State of|BOL
Plurinational State of Bolivia|BOL
Venezuela, Bolivarian Republic of|VEN
Bolivarian Republic of Venezuela|VEN
Tanzania, United Republic of|TZA
United Republic of Tanzania|TZA
Moldova, Republic of|MDA
Republic of Moldova|MDA
Brunei Darussalam|BRN
Cape Verde|CPV
Ivory Coast|CIV
Swaziland|SWZ
Kingdom of Eswatini|SWZ
Macedonia|MKD
Republic of North Macedonia|MKD
Turkiye|TUR
Republic of Turkiye|TUR
Burma|MMR
East Timor|TLS
Timor Leste|TLS
Congo, Democratic Republic of the|COD
Congo (Kinshasa)|COD
DR Congo|COD
DRC|COD
Democratic Republic of Congo|COD
Congo-Kinshasa|COD
Republic of the Congo|COG
Congo, Republic of the|COG
Congo (Brazzaville)|COG
Congo-Brazzaville|COG
Gambia, The|GMB
The Gambia|GMB
Bahamas, The|BHS
The Bahamas|BHS
The Netherlands|NLD
Holland|NLD
Holy See|VAT
Vatican|VAT
Vatican City State|VAT
Palestinian Territory|PSE
State of Palestine|PSE
Palestinian Territories|PSE
West Bank|PSE
Gaza|PSE
Gaza Strip|PSE
Micronesia, Federated States of|FSM
Federated States of Micronesia|FSM
Hong Kong SAR|HKG
Hong Kong SAR China|HKG
Macau|MAC
Macao SAR|MAC
Taiwan, Province of China|TWN
Republic of China|TWN
Chinese Taipei|TWN
Mainland China|CHN
People's Republic of China|CHN
PRC|CHN
Falkland Islands (Malvinas)|FLK
Islas Malvinas|FLK
Reunion Island|REU
Saint Helena, Ascension and Tristan da Cunha|SHN
St. Helena|SHN
St. Kitts and Nevis|KNA
St. Lucia|LCA
St. Vincent and the Grenadines|VCT
St. Martin|MAF
St. Pierre and Miquelon|SPM
St. Barthelemy|BLM
Sint Maarten (Dutch part)|SXM
Saint Martin (French part)|MAF
Sao Tome & Principe|STP
Trinidad & Tobago|TTO
Antigua & Barbuda|ATG
Bosnia & Herzegovina|BIH
Bosnia|BIH
Turks & Caicos Islands|TCA
Wallis & Futuna|WLF
Svalbard|SJM
Aland|ALA
Curacao|CUW
Virgin Islands, British|VGB
Virgin Islands, U.S.|VIR
US Virgin Islands|VIR
U.S. Virgin Islands|VIR
Virgin Islands (US)|VIR
Virgin Islands (British)|VGB
Myanmar (Burma)|MMR
Eswatini (Swaziland)|SWZ
Czechia (Czech Republic)|CZE
Cabo Verde (Cape Verde)|CPV
Kyrgyz Republic|KGZ
Slovak Republic|SVK
Republic of Serbia|SRB
Serbia and Montenegro|SRB
Libyan Arab Jamahiriya|LBY
Brasil|BRA
Deutschland|DEU
Espana|ESP
Italia|ITA
Osterreich|AUT
Schweiz|CHE
Suisse|CHE
Svizzera|CHE
Belgique|BEL
Belgie|BEL
Nederland|NLD
Sverige|SWE
Norge|NOR
Danmark|DNK
Suomi|FIN
Polska|POL
Hellas|GRC
Magyarorszag|HUN
Republic of Kosovo|XKX
"""


def _key(value: str) -> str:
    """Comparison form of a name: lowercase, accents folded, punctuation dropped."""
    folded = unicodedata.normalize("NFKD", value)
    folded = "".join(ch for ch in folded if not unicodedata.combining(ch))
    folded = folded.lower().replace("&", " and ")
    folded = re.sub(r"[^a-z0-9]+", " ", folded)
    return re.sub(r"\s+", " ", folded).strip()


def _build() -> tuple[dict[str, str], dict[str, str], dict[str, str]]:
    names: dict[str, str] = {}  # ISO3 -> display name
    iso2: dict[str, str] = {}  # ISO2 -> ISO3
    by_name: dict[str, str] = {}  # normalised name or alias -> ISO3
    for line in _COUNTRIES.strip().splitlines():
        a3, a2, name = line.split("|", 2)
        names[a3] = name
        iso2[a2] = a3
        by_name[_key(name)] = a3
    for line in _ALIASES.strip().splitlines():
        alias, a3 = line.rsplit("|", 1)
        if a3 not in names:  # a typo in the table must not pass silently
            raise ValueError(f"alias {alias!r} points at unknown ISO3 {a3!r}")
        by_name.setdefault(_key(alias), a3)
    return names, iso2, by_name


_NAMES, _ISO2, _BY_NAME = _build()

#: The resolution, in Natural Earth metres-per-unit, of the world outline a
#: country map draws on (``geo.resolution``). 1:50m rather than Plotly's default
#: 1:110m: coastlines are smoother at a regional focus, and Malta, Singapore,
#: Luxembourg, Andorra or Bahrain get a shape.
GEO_RESOLUTION = 50

#: The ISO3 ids of plotly.js's world outline at that resolution
#: (``dist/topojson/world_50m.json``, ``objects.countries``), the one file a
#: country map draws on, whatever region it frames. A code with no shape there
#: (Gibraltar, Tuvalu, Reunion...) is valid but undrawn: Plotly drops it
#: without a word, so the renderer lists it next to the unmatched values.
#: ``test_drawn_ids_match_plotly_outline`` checks this against the plotly.js
#: the viewer bundles.
WORLD_OUTLINE_ISO3: frozenset[str] = frozenset(
    """
    ABW AFG AGO AIA ALA ALB AND ARE ARG ARM ASM ATA ATF ATG AUS AUT AZE BDI BEL BEN BFA BGD
    BGR BHR BHS BIH BLM BLR BLZ BMU BOL BRA BRB BRN BTN BWA CAF CAN CHE CHL CHN CIV CMR COD
    COG COK COL COM CPV CRI CUB CUW CYM CYP CZE DEU DJI DMA DNK DOM DZA ECU EGY ERI ESH ESP
    EST ETH FIN FJI FLK FRA FRO FSM GAB GBR GEO GGY GHA GIN GMB GNB GNQ GRC GRD GRL GTM GUM
    GUY HKG HMD HND HRV HTI HUN IDN IMN IND IOT IRL IRN IRQ ISL ISR ITA JAM JEY JOR JPN KAZ
    KEN KGZ KHM KIR KNA KOR KWT LAO LBN LBR LBY LCA LIE LKA LSO LTU LUX LVA MAC MAF MAR MCO
    MDA MDG MDV MEX MHL MKD MLI MLT MMR MNE MNG MNP MOZ MRT MSR MUS MWI MYS NAM NCL NER NFK
    NGA NIC NIU NLD NOR NPL NRU NZL OMN PAK PAN PCN PER PHL PLW PNG POL PRI PRK PRT PRY PSE
    PYF QAT ROU RUS RWA SAU SDN SEN SGP SGS SHN SLB SLE SLV SMR SOM SPM SRB SSD STP SUR SVK
    SVN SWE SWZ SXM SYC SYR TCA TCD TGO THA TJK TKM TLS TON TTO TUN TUR TWN TZA UGA UKR URY
    USA UZB VAT VCT VEN VGB VIR VNM VUT WLF WSM YEM ZAF ZMB ZWE
    """.split()
)


def country_name(iso3: str) -> str:
    """English short name of an ISO3 code (the code itself when unknown)."""
    return _NAMES.get(iso3, iso3)


def to_iso3(value: Any, mode: str = "iso3") -> str | None:
    """The ISO3 code ``value`` stands for under ``mode``, or None if unmatched.

    ``mode`` says how the column is written: ``iso3`` (``FRA``), ``iso2``
    (``FR``) or ``country_names`` (``France``, ``Viet Nam``, ``UK``...). The
    other spellings are not guessed: a column that mixes them is a column the
    author should say what it is, and the unmatched list will show what was
    left out.
    """
    if value is None:
        return None
    text = str(value).strip()
    if not text or text.lower() in ("nan", "none", "null"):
        return None
    if mode == "iso3":
        code = text.upper()
        return code if code in _NAMES else None
    if mode == "iso2":
        return _ISO2.get(text.upper())
    return _BY_NAME.get(_key(text))


def resolve_locations(
    values: Iterable[Any], mode: str = "iso3"
) -> tuple[list[str | None], list[str]]:
    """ISO3 per value (None where unmatched) and the distinct unmatched values.

    Blank and missing values are not "unmatched": they carry no claim to
    place. The unmatched list keeps first-seen order and the value as written.
    """
    cache: dict[str, str | None] = {}
    iso3: list[str | None] = []
    unmatched: list[str] = []
    seen: set[str] = set()
    for value in values:
        if value is None:
            iso3.append(None)
            continue
        text = str(value).strip()
        if not text or text.lower() in ("nan", "none", "null"):
            iso3.append(None)
            continue
        if text not in cache:
            cache[text] = to_iso3(text, mode)
        code = cache[text]
        iso3.append(code)
        if code is None and text not in seen:
            seen.add(text)
            unmatched.append(text)
    return iso3, unmatched
