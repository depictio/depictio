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


#: Where a value label sits on each drawn country, and how much room it has:
#: ``(lat, lon, area)`` of the country's largest polygon on the same outline
#: (``world_50m``): its pole of inaccessibility (the point farthest from its
#: edges, so a label on Italy or Croatia lands on land, where a centroid fell
#: in the Adriatic), and its area in square degrees scaled by cos(lat), an
#: equal-area proxy a renderer compares with its frame's to skip countries too
#: small to hold a label. The largest polygon, not the whole country: France's
#: label belongs in France, not between it and French Guiana. Generated from
#: the plotly.js the viewer bundles;
#: ``test_label_points_cover_the_outline`` keeps the ids in step.
LABEL_POINTS: dict[str, tuple[float, float, float]] = {
    "ABW": (12.6, -70.0, 0.01),
    "AFG": (34.2, 66.5, 51.95),
    "AGO": (-13.3, 17.8, 100.67),
    "AIA": (18.2, -63.0, 0.01),
    "ALA": (60.3, 20.0, 0.05),
    "ALB": (40.6, 20.1, 2.3),
    "AND": (42.5, 1.5, 0.04),
    "ARE": (23.5, 54.5, 5.72),
    "ARG": (-30.3, -63.9, 225.23),
    "ARM": (40.6, 44.6, 2.4),
    "ASM": (-14.3, -170.7, 0.01),
    "ATA": (-75.7, 105.0, 878.45),
    "ATF": (-49.3, 69.2, 0.54),
    "ATG": (17.1, -61.8, 0.02),
    "AUS": (-23.2, 132.3, 619.39),
    "AUT": (47.6, 14.5, 6.79),
    "AZE": (40.4, 47.2, 6.61),
    "BDI": (-3.4, 29.8, 2.19),
    "BEL": (50.8, 4.7, 2.47),
    "BEN": (10.4, 2.4, 9.42),
    "BFA": (12.8, -1.0, 22.15),
    "BGD": (24.3, 89.8, 10.76),
    "BGR": (42.7, 24.3, 9.09),
    "BHR": (26.0, 50.5, 0.04),
    "BHS": (24.7, -78.0, 0.28),
    "BIH": (44.2, 17.9, 4.17),
    "BLM": (17.9, -62.8, 0.0),
    "BLR": (53.4, 28.4, 16.72),
    "BLZ": (17.5, -88.7, 1.83),
    "BMU": (32.3, -64.7, 0.01),
    "BOL": (-16.7, -64.6, 88.32),
    "BRA": (-12.6, -49.1, 690.16),
    "BRB": (13.2, -59.6, 0.03),
    "BRN": (4.4, 114.5, 0.35),
    "BTN": (27.5, 89.9, 3.24),
    "BWA": (-22.0, 24.3, 47.04),
    "CAF": (7.0, 21.7, 50.23),
    "CAN": (58.0, -113.1, 659.49),
    "CHE": (46.8, 7.6, 3.33),
    "CHL": (-23.5, -69.0, 54.26),
    "CHN": (32.8, 108.1, 760.76),
    "CIV": (7.5, -5.5, 26.07),
    "CMR": (4.5, 12.4, 37.72),
    "COD": (-1.8, 23.3, 189.39),
    "COG": (0.1, 16.0, 28.06),
    "COK": (-21.2, -159.8, 0.01),
    "COL": (3.3, -73.3, 92.28),
    "COM": (-11.7, 43.3, 0.08),
    "CPV": (15.1, -23.6, 0.07),
    "CRI": (10.1, -84.0, 4.15),
    "CUB": (20.6, -76.4, 8.57),
    "CUW": (12.1, -68.9, 0.04),
    "CYM": (19.3, -81.3, 0.02),
    "CYP": (34.9, 32.7, 0.46),
    "CZE": (49.9, 14.4, 6.35),
    "DEU": (51.6, 9.9, 28.66),
    "DJI": (11.4, 42.2, 1.75),
    "DMA": (15.5, -61.3, 0.05),
    "DNK": (56.1, 9.1, 2.36),
    "DOM": (19.1, -70.9, 3.93),
    "DZA": (27.4, 2.9, 188.4),
    "ECU": (-1.2, -78.2, 20.04),
    "EGY": (26.0, 29.4, 81.41),
    "ERI": (16.0, 38.1, 9.96),
    "ESH": (26.5, -10.8, 7.32),
    "ESP": (39.4, -3.7, 39.97),
    "EST": (58.8, 25.9, 3.34),
    "ETH": (8.4, 38.5, 91.64),
    "FIN": (62.6, 26.2, 26.69),
    "FJI": (-17.8, 177.9, 0.88),
    "FLK": (-51.7, -58.7, 0.52),
    "FRA": (47.2, 2.4, 43.44),
    "FRO": (62.2, -6.9, 0.05),
    "FSM": (6.9, 158.2, 0.03),
    "GAB": (-0.6, 11.4, 21.07),
    "GBR": (52.6, -1.6, 17.47),
    "GEO": (42.3, 42.6, 5.61),
    "GGY": (49.5, -2.6, 0.0),
    "GHA": (7.0, -1.2, 19.38),
    "GIN": (10.7, -10.0, 19.81),
    "GMB": (13.6, -15.3, 0.83),
    "GNB": (12.1, -14.5, 2.53),
    "GNQ": (1.6, 10.3, 2.0),
    "GRC": (39.8, 21.6, 8.67),
    "GRD": (12.1, -61.7, 0.02),
    "GRL": (77.1, -40.8, 173.44),
    "GTM": (15.0, -90.5, 8.77),
    "GUM": (13.4, 144.7, 0.04),
    "GUY": (2.8, -58.7, 17.12),
    "HKG": (22.5, 114.2, 0.06),
    "HMD": (-53.1, 73.5, 0.03),
    "HND": (14.7, -87.2, 9.17),
    "HRV": (45.8, 16.5, 4.15),
    "HTI": (19.2, -72.2, 2.1),
    "HUN": (47.1, 20.1, 7.51),
    "IDN": (-1.0, 114.2, 43.01),
    "IMN": (54.2, -4.6, 0.05),
    "IND": (22.5, 79.4, 255.87),
    "IOT": (-7.4, 72.4, 0.01),
    "IRL": (53.1, -7.5, 5.55),
    "IRN": (32.2, 55.1, 131.38),
    "IRQ": (33.1, 43.0, 35.38),
    "ISL": (64.7, -18.9, 8.18),
    "ISR": (30.9, 34.9, 1.8),
    "ITA": (45.1, 10.6, 20.26),
    "JAM": (18.1, -77.3, 0.88),
    "JEY": (49.2, -2.1, 0.01),
    "JOR": (30.7, 36.4, 7.19),
    "JPN": (36.2, 138.6, 18.44),
    "KAZ": (48.3, 69.8, 219.68),
    "KEN": (0.4, 37.9, 48.14),
    "KGZ": (41.7, 74.8, 16.11),
    "KHM": (12.6, 104.5, 14.68),
    "KIR": (1.8, -157.4, 0.03),
    "KNA": (17.4, -62.8, 0.01),
    "KOR": (36.2, 128.0, 7.57),
    "KWT": (29.4, 47.3, 1.35),
    "LAO": (19.7, 102.6, 18.49),
    "LBN": (34.2, 36.1, 0.8),
    "LBR": (6.4, -9.4, 7.74),
    "LBY": (27.4, 14.6, 131.67),
    "LCA": (13.9, -61.0, 0.04),
    "LIE": (47.1, 9.5, 0.01),
    "LKA": (7.1, 80.9, 5.32),
    "LSO": (-29.4, 28.4, 2.43),
    "LTU": (55.3, 24.3, 5.21),
    "LUX": (49.7, 6.1, 0.21),
    "LVA": (56.8, 26.3, 5.2),
    "MAC": (22.2, 113.5, 0.0),
    "MAF": (18.1, -63.1, 0.0),
    "MAR": (31.8, -6.7, 47.2),
    "MCO": (43.8, 7.4, 0.0),
    "MDA": (47.6, 28.3, 2.67),
    "MDG": (-18.3, 46.7, 48.16),
    "MDV": (4.2, 73.5, 0.0),
    "MEX": (23.7, -101.8, 158.86),
    "MHL": (7.1, 171.1, 0.01),
    "MKD": (41.5, 21.4, 2.05),
    "MLI": (18.6, -1.9, 101.93),
    "MLT": (35.9, 14.4, 0.02),
    "MMR": (21.6, 96.0, 53.41),
    "MNE": (42.9, 19.2, 1.1),
    "MNG": (46.1, 104.6, 126.29),
    "MNP": (15.2, 145.8, 0.01),
    "MOZ": (-13.9, 38.1, 64.11),
    "MRT": (19.3, -9.8, 84.09),
    "MSR": (16.7, -62.2, 0.01),
    "MUS": (-20.3, 57.6, 0.15),
    "MWI": (-13.4, 33.8, 9.68),
    "MYS": (2.5, 113.8, 15.81),
    "NAM": (-20.5, 17.1, 66.66),
    "NCL": (-21.1, 165.1, 1.34),
    "NER": (17.6, 10.3, 95.97),
    "NFK": (-29.0, 168.0, 0.0),
    "NGA": (9.4, 7.3, 73.73),
    "NIC": (12.5, -85.2, 10.43),
    "NIU": (-19.1, -169.9, 0.02),
    "NLD": (52.4, 5.7, 2.88),
    "NOR": (60.8, 9.9, 25.18),
    "NPL": (28.9, 82.1, 11.9),
    "NRU": (-0.5, 166.9, 0.0),
    "NZL": (-45.1, 169.4, 12.07),
    "OMN": (22.1, 57.4, 25.08),
    "PAK": (31.6, 71.8, 70.81),
    "PAN": (8.4, -80.9, 5.92),
    "PCN": (-24.4, -128.3, 0.0),
    "PER": (-13.0, -73.1, 105.2),
    "PHL": (17.0, 121.4, 8.51),
    "PLW": (7.5, 134.6, 0.03),
    "PNG": (-5.5, 143.0, 32.48),
    "POL": (52.2, 19.6, 25.29),
    "PRI": (18.2, -66.3, 0.7),
    "PRK": (40.0, 126.4, 9.91),
    "PRT": (40.6, -7.8, 7.1),
    "PRY": (-21.7, -60.2, 32.43),
    "PSE": (32.2, 35.3, 0.48),
    "PYF": (-17.6, -149.5, 0.08),
    "QAT": (25.1, 51.2, 0.9),
    "ROU": (45.8, 25.0, 19.07),
    "RUS": (62.0, 108.0, 1348.31),
    "RWA": (-1.8, 30.3, 2.05),
    "SAU": (23.7, 44.8, 156.01),
    "SDN": (16.7, 29.5, 150.84),
    "SEN": (15.2, -14.9, 15.96),
    "SGP": (1.4, 103.8, 0.04),
    "SGS": (-54.2, -36.9, 0.29),
    "SHN": (-16.0, -5.7, 0.01),
    "SLB": (-9.6, 160.1, 0.42),
    "SLE": (8.7, -11.8, 5.77),
    "SLV": (13.9, -89.3, 1.64),
    "SMR": (43.9, 12.5, 0.01),
    "SOM": (2.5, 43.0, 38.36),
    "SPM": (46.9, -56.3, 0.01),
    "SRB": (44.1, 20.7, 6.28),
    "SSD": (7.1, 30.5, 50.49),
    "STP": (0.2, 6.6, 0.07),
    "SUR": (4.2, -56.0, 11.76),
    "SVK": (48.7, 18.9, 3.92),
    "SVN": (46.1, 15.0, 1.64),
    "SWE": (64.8, 17.7, 35.52),
    "SWZ": (-26.6, 31.4, 1.37),
    "SXM": (18.0, -63.0, 0.0),
    "SYC": (-4.6, 55.5, 0.01),
    "SYR": (35.1, 38.3, 15.02),
    "TCA": (21.8, -71.7, 0.01),
    "TCD": (17.4, 19.5, 103.08),
    "TGO": (8.9, 1.0, 4.64),
    "THA": (15.5, 101.3, 41.7),
    "TJK": (38.6, 69.4, 11.48),
    "TKM": (39.7, 58.9, 38.1),
    "TLS": (-8.9, 125.5, 1.16),
    "TON": (-21.2, -175.2, 0.02),
    "TTO": (10.3, -61.3, 0.4),
    "TUN": (32.8, 9.9, 12.61),
    "TUR": (39.4, 33.9, 61.21),
    "TWN": (23.5, 120.8, 2.9),
    "TZA": (-5.6, 34.1, 76.33),
    "UGA": (2.0, 33.0, 19.59),
    "UKR": (49.4, 32.3, 46.13),
    "URY": (-33.0, -56.0, 14.37),
    "USA": (39.2, -98.2, 643.58),
    "UZB": (41.9, 63.8, 36.19),
    "VAT": (41.9, 12.4, 0.0),
    "VCT": (13.3, -61.2, 0.02),
    "VEN": (7.2, -64.2, 73.9),
    "VGB": (18.5, -64.4, 0.0),
    "VIR": (17.7, -64.8, 0.02),
    "VNM": (21.7, 105.4, 26.61),
    "VUT": (-15.4, 167.0, 0.33),
    "WLF": (-14.3, -178.1, 0.01),
    "WSM": (-13.6, -172.5, 0.13),
    "YEM": (15.3, 45.0, 36.49),
    "ZAF": (-29.8, 24.8, 101.45),
    "ZMB": (-14.7, 26.2, 61.15),
    "ZWE": (-18.9, 29.9, 31.58),
}


#: The region each country belongs to, for a country map framing one
#: (``geo_scope``: the keys of ``render._GEO_FRAMES`` other than ``world``).
#: A region frame is a window, and the window shows neighbours: this table is
#: what says which of them the map is *about*, so a Europe map colours and
#: counts Europe, and Egypt or Israel in its window stay no-data grey.
#:
#: The UN M49 geoscheme, with the Americas split at Panama/Colombia (Central
#: America, the Caribbean and Greenland are North America) and Western Asia
#: under Asia, except where the Europe frame says otherwise: Russia, Turkey,
#: Cyprus and the Caucasus (Georgia, Armenia, Azerbaijan) are European, as in
#: the Council of Europe and European statistics; Israel, the Levant and North
#: Africa are not. ``test_every_country_has_a_region`` holds every code to one.
_REGIONS = {
    "europe": """
        ALA ALB AND ARM AUT AZE BEL BGR BIH BLR CHE CYP CZE DEU DNK ESP EST FIN FRA
        FRO GBR GEO GGY GIB GRC HRV HUN IMN IRL ISL ITA JEY LIE LTU LUX LVA MCO MDA
        MKD MLT MNE NLD NOR POL PRT ROU RUS SJM SMR SRB SVK SVN SWE TUR UKR VAT XKX
    """,
    "africa": """
        AGO ATF BDI BEN BFA BWA CAF CIV CMR COD COG COM CPV DJI DZA EGY ERI ESH ETH
        GAB GHA GIN GMB GNB GNQ IOT KEN LBR LBY LSO MAR MDG MLI MOZ MRT MUS MWI MYT
        NAM NER NGA REU RWA SDN SEN SHN SLE SOM SSD STP SWZ SYC TCD TGO TUN TZA UGA
        ZAF ZMB ZWE
    """,
    "asia": """
        AFG ARE BGD BHR BRN BTN CHN HKG IDN IND IRN IRQ ISR JOR JPN KAZ KGZ KHM KOR
        KWT LAO LBN LKA MAC MDV MMR MNG MYS NPL OMN PAK PHL PRK PSE QAT SAU SGP SYR
        THA TJK TKM TLS TWN UZB VNM YEM
    """,
    "north america": """
        ABW AIA ATG BES BHS BLM BLZ BMU BRB CAN CRI CUB CUW CYM DMA DOM GLP GRD GRL
        GTM HND HTI JAM KNA LCA MAF MEX MSR MTQ NIC PAN PRI SLV SPM SXM TCA TTO USA
        VCT VGB VIR
    """,
    "south america": """
        ARG BOL BRA BVT CHL COL ECU FLK GUF GUY PER PRY SGS SUR URY VEN
    """,
    "oceania": """
        ASM AUS CCK COK CXR FJI FSM GUM HMD KIR MHL MNP NCL NFK NIU NRU NZL PCN PLW
        PNG PYF SLB TKL TON TUV UMI VUT WLF WSM
    """,
    "antarctica": "ATA",
}

#: ISO3 -> region (``_REGIONS`` inverted).
COUNTRY_REGION: dict[str, str] = {
    code: region for region, codes in _REGIONS.items() for code in codes.split()
}

#: The regions a ``geo_scope`` can name.
REGIONS: tuple[str, ...] = tuple(_REGIONS)


def in_scope(iso3: str | None, geo_scope: str) -> bool:
    """Whether ``iso3`` belongs to the map ``geo_scope`` frames.

    Every country belongs to the world (and to a scope that names no region);
    under a region, only that region's countries do.
    """
    if iso3 is None:
        return False
    if geo_scope not in _REGIONS:
        return True
    return COUNTRY_REGION.get(iso3) == geo_scope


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
