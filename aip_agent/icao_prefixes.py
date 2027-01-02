"""Countries behind the two-letter ICAO location prefixes, for naming a source found from a link."""

_TABLE = """
AG Solomon Islands|AN Nauru|AY Papua New Guinea|BG Greenland|BI Iceland|BK Kosovo|DA Algeria|DB Benin|DF Burkina Faso
DG Ghana|DI Côte d'Ivoire|DN Nigeria|DR Niger|DT Tunisia|DX Togo|EB Belgium|ED Germany|EE Estonia|EF Finland
EG United Kingdom|EH Netherlands|EI Ireland|EK Denmark|EL Luxembourg|EN Norway|EP Poland|ES Sweden|ET Germany
EV Latvia|EY Lithuania|FA South Africa|FB Botswana|FC Congo|FD Eswatini|FE Central African Republic
FG Equatorial Guinea|FI Mauritius|FK Cameroon|FL Zambia|FM Madagascar|FN Angola|FO Gabon|FP São Tomé and Príncipe
FQ Mozambique|FS Seychelles|FT Chad|FV Zimbabwe|FW Malawi|FX Lesotho|FY Namibia|FZ DR Congo|GA Mali|GB Gambia
GC Spain|GE Spain|GF Sierra Leone|GG Guinea-Bissau|GL Liberia|GM Morocco|GO Senegal|GQ Mauritania|GU Guinea|GV Cabo Verde
HA Ethiopia|HB Burundi|HC Somalia|HD Djibouti|HE Egypt|HH Eritrea|HK Kenya|HL Libya|HR Rwanda|HS Sudan|HT Tanzania
HU Uganda|LA Albania|LB Bulgaria|LC Cyprus|LD Croatia|LE Spain|LF France|LG Greece|LH Hungary|LI Italy|LJ Slovenia
LK Czechia|LL Israel|LM Malta|LO Austria|LP Portugal|LQ Bosnia and Herzegovina|LR Romania|LS Switzerland|LT Türkiye
LU Moldova|LW North Macedonia|LY Serbia and Montenegro|LZ Slovakia|MB Turks and Caicos Islands|MD Dominican Republic
MG Guatemala|MH Honduras|MK Jamaica|MM Mexico|MN Nicaragua|MP Panama|MR Costa Rica|MS El Salvador|MT Haiti|MU Cuba
MW Cayman Islands|MY Bahamas|MZ Belize|NF Fiji|NZ New Zealand|OA Afghanistan|OB Bahrain|OE Saudi Arabia|OI Iran
OJ Jordan|OK Kuwait|OL Lebanon|OM United Arab Emirates|OO Oman|OP Pakistan|OR Iraq|OS Syria|OT Qatar|OY Yemen
RC Taiwan|RJ Japan|RK South Korea|RO Japan|RP Philippines|SA Argentina|SB Brazil|SC Chile|SE Ecuador|SG Paraguay
SK Colombia|SL Bolivia|SM Suriname|SP Peru|SU Uruguay|SV Venezuela|SY Guyana|TN Curaçao, Aruba and Sint Maarten
TT Trinidad and Tobago|UA Kazakhstan|UB Azerbaijan|UC Kyrgyzstan|UD Armenia|UG Georgia|UK Ukraine|UM Belarus
UT Tajikistan, Turkmenistan and Uzbekistan|VA India|VC Sri Lanka|VD Cambodia|VE India|VG Bangladesh|VH Hong Kong
VI India|VL Laos|VM Macao|VN Nepal|VO India|VQ Bhutan|VR Maldives|VT Thailand|VV Viet Nam|VY Myanmar
WA Indonesia|WB Malaysia and Brunei|WI Indonesia|WM Malaysia|WS Singapore|ZB China|ZG China|ZH China|ZJ China
ZK North Korea|ZL China|ZM Mongolia|ZP China|ZS China|ZU China|ZW China|ZY China
"""

COUNTRIES = {entry[:2]: entry[3:].strip() for line in _TABLE.strip().splitlines() for entry in line.split("|")}
