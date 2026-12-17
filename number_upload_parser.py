"""Smart multi-format phone number file parser & accurate ITU-T E.164 country detector.

Supports: .txt, .csv, .tsv, .xlsx, .xlsm, .xls, .ods, .json, .jsonl, .ndjson,
          .xml, .html, .htm, .docx, .vcf, .rtf, .zip (and plain-text files).

Design goals:
- Zero-dependency fast path for .xlsx, .xlsm, .ods, .docx, .csv, .tsv, .txt,
  .json, .xml, .html, .vcf, .zip using Python stdlib (with optional openpyxl /
  xlrd / BeautifulSoup fallbacks when installed).
- Extract ONLY valid international phone numbers — ignores headers, serial IDs,
  dates, timestamps, prices, ranges, emails, URLs, and text columns.
- Handle Excel quirks: float suffix '.0', scientific notation ('3.93204E+11'),
  UTF-8 BOM, UTF-16, rich-text sharedStrings, sparse columns, multiple sheets.
- Accurate ITU-T E.164 country detection for 240+ countries & territories,
  including shared dial codes:
    * +1 NANP: US vs Canada (all Canadian area codes) vs Dominican Republic
      (1809/1829/1849), Puerto Rico (1787/1939), Jamaica (1876/1658), and all
      Caribbean/Pacific NANP islands.
    * +7: Russia vs Kazakhstan (76/77).
    * Complete Africa/Europe/Asia/Americas/Oceania coverage (including DR Congo
      243, Bosnia 387, Montenegro 382, Kosovo 383, Macau 853, Fiji 679, etc.).
"""

from __future__ import annotations

import csv
import io
import json
import os
import re
import zipfile
import xml.etree.ElementTree as ET
from collections import Counter
from decimal import Decimal, InvalidOperation

try:
    from bs4 import BeautifulSoup
except Exception:
    BeautifulSoup = None


# ---------------------------------------------------------------------------
# Complete ITU-T E.164 Country Database
# Format: key -> (dial_code, iso, name, flag_char, min_len, max_len)
# Lengths are TOTAL international digit lengths including country code.
# ---------------------------------------------------------------------------
ITU_COUNTRY_DB: dict[str, tuple[str, str, str, str, int, int]] = {
    # Zone 1 — NANP (strictly 11 digits: 1 + NPA + NXX + XXXX)
    "1":    ("1", "US", "United States", "🇺🇸", 11, 11),
    "CA":   ("1", "CA", "Canada", "🇨🇦", 11, 11),
    "1242": ("1242", "BS", "Bahamas", "🇧🇸", 11, 11),
    "1246": ("1246", "BB", "Barbados", "🇧🇧", 11, 11),
    "1264": ("1264", "AI", "Anguilla", "🇦🇮", 11, 11),
    "1268": ("1268", "AG", "Antigua & Barbuda", "🇦🇬", 11, 11),
    "1284": ("1284", "VG", "British Virgin Islands", "🇻🇬", 11, 11),
    "1340": ("1340", "VI", "US Virgin Islands", "🇻🇮", 11, 11),
    "1345": ("1345", "KY", "Cayman Islands", "🇰🇾", 11, 11),
    "1441": ("1441", "BM", "Bermuda", "🇧🇲", 11, 11),
    "1473": ("1473", "GD", "Grenada", "🇬🇩", 11, 11),
    "1649": ("1649", "TC", "Turks & Caicos", "🇹🇨", 11, 11),
    "1664": ("1664", "MS", "Montserrat", "🇲🇸", 11, 11),
    "1670": ("1670", "MP", "Northern Mariana Islands", "🇲🇵", 11, 11),
    "1671": ("1671", "GU", "Guam", "🇬🇺", 11, 11),
    "1684": ("1684", "AS", "American Samoa", "🇦🇸", 11, 11),
    "1721": ("1721", "SX", "Sint Maarten", "🇸🇽", 11, 11),
    "1758": ("1758", "LC", "Saint Lucia", "🇱🇨", 11, 11),
    "1767": ("1767", "DM", "Dominica", "🇩🇲", 11, 11),
    "1784": ("1784", "VC", "Saint Vincent & Grenadines", "🇻🇨", 11, 11),
    "1787": ("1787", "PR", "Puerto Rico", "🇵🇷", 11, 11),
    "1809": ("1809", "DO", "Dominican Republic", "🇩🇴", 11, 11),
    "1868": ("1868", "TT", "Trinidad & Tobago", "🇹🇹", 11, 11),
    "1869": ("1869", "KN", "Saint Kitts & Nevis", "🇰🇳", 11, 11),
    "1876": ("1876", "JM", "Jamaica", "🇯🇲", 11, 11),

    # Zone 2 — Africa & Atlantic
    "20":   ("20", "EG", "Egypt", "🇪🇬", 10, 12),
    "211":  ("211", "SS", "South Sudan", "🇸🇸", 12, 12),
    "212":  ("212", "MA", "Morocco", "🇲🇦", 12, 12),
    "213":  ("213", "DZ", "Algeria", "🇩🇿", 11, 12),
    "216":  ("216", "TN", "Tunisia", "🇹🇳", 11, 11),
    "218":  ("218", "LY", "Libya", "🇱🇾", 11, 13),
    "220":  ("220", "GM", "Gambia", "🇬🇲", 10, 10),
    "221":  ("221", "SN", "Senegal", "🇸🇳", 12, 12),
    "222":  ("222", "MR", "Mauritania", "🇲🇷", 11, 11),
    "223":  ("223", "ML", "Mali", "🇲🇱", 11, 11),
    "224":  ("224", "GN", "Guinea", "🇬🇳", 11, 12),
    "225":  ("225", "CI", "Cote d Ivoire", "🇨🇮", 11, 13),
    "226":  ("226", "BF", "Burkina Faso", "🇧🇫", 11, 11),
    "227":  ("227", "NE", "Niger", "🇳🇪", 11, 11),
    "228":  ("228", "TG", "Togo", "🇹🇬", 11, 11),
    "229":  ("229", "BJ", "Benin", "🇧🇯", 11, 13),
    "230":  ("230", "MU", "Mauritius", "🇲🇺", 10, 11),
    "231":  ("231", "LR", "Liberia", "🇱🇷", 10, 12),
    "232":  ("232", "SL", "Sierra Leone", "🇸🇱", 11, 11),
    "233":  ("233", "GH", "Ghana", "🇬🇭", 12, 12),
    "234":  ("234", "NG", "Nigeria", "🇳🇬", 11, 13),
    "235":  ("235", "TD", "Chad", "🇹🇩", 11, 11),
    "236":  ("236", "CF", "Central African Republic", "🇨🇫", 11, 11),
    "237":  ("237", "CM", "Cameroon", "🇨🇲", 11, 12),
    "238":  ("238", "CV", "Cape Verde", "🇨🇻", 10, 10),
    "239":  ("239", "ST", "Sao Tome & Principe", "🇸🇹", 10, 10),
    "240":  ("240", "GQ", "Equatorial Guinea", "🇬🇶", 12, 12),
    "241":  ("241", "GA", "Gabon", "🇬🇦", 10, 11),
    "242":  ("242", "CG", "Congo", "🇨🇬", 12, 12),
    "243":  ("243", "CD", "DR Congo", "🇨🇩", 12, 12),
    "244":  ("244", "AO", "Angola", "🇦🇴", 12, 12),
    "245":  ("245", "GW", "Guinea-Bissau", "🇬🇼", 10, 12),
    "246":  ("246", "IO", "British Indian Ocean Territory", "🇮🇴", 10, 10),
    "247":  ("247", "AC", "Ascension Island", "🇦🇨", 7, 9),
    "248":  ("248", "SC", "Seychelles", "🇸🇨", 10, 10),
    "249":  ("249", "SD", "Sudan", "🇸🇩", 12, 12),
    "250":  ("250", "RW", "Rwanda", "🇷🇼", 12, 12),
    "251":  ("251", "ET", "Ethiopia", "🇪🇹", 12, 12),
    "252":  ("252", "SO", "Somalia", "🇸🇴", 10, 12),
    "253":  ("253", "DJ", "Djibouti", "🇩🇯", 11, 11),
    "254":  ("254", "KE", "Kenya", "🇰🇪", 12, 12),
    "255":  ("255", "TZ", "Tanzania", "🇹🇿", 12, 12),
    "256":  ("256", "UG", "Uganda", "🇺🇬", 12, 12),
    "257":  ("257", "BI", "Burundi", "🇧🇮", 11, 11),
    "258":  ("258", "MZ", "Mozambique", "🇲🇿", 11, 12),
    "260":  ("260", "ZM", "Zambia", "🇿🇲", 12, 12),
    "261":  ("261", "MG", "Madagascar", "🇲🇬", 12, 12),
    "262":  ("262", "RE", "Reunion", "🇷🇪", 12, 12),
    "263":  ("263", "ZW", "Zimbabwe", "🇿🇼", 11, 12),
    "264":  ("264", "NA", "Namibia", "🇳🇦", 11, 12),
    "265":  ("265", "MW", "Malawi", "🇲🇼", 10, 12),
    "266":  ("266", "LS", "Lesotho", "🇱🇸", 11, 11),
    "267":  ("267", "BW", "Botswana", "🇧🇼", 10, 11),
    "268":  ("268", "SZ", "Eswatini", "🇸🇿", 11, 11),
    "269":  ("269", "KM", "Comoros", "🇰🇲", 10, 10),
    "27":   ("27", "ZA", "South Africa", "🇿🇦", 11, 11),
    "290":  ("290", "SH", "Saint Helena", "🇸🇭", 7, 8),
    "291":  ("291", "ER", "Eritrea", "🇪🇷", 10, 10),
    "297":  ("297", "AW", "Aruba", "🇦🇼", 10, 10),
    "298":  ("298", "FO", "Faroe Islands", "🇫🇴", 9, 9),
    "299":  ("299", "GL", "Greenland", "🇬🇱", 9, 9),

    # Zones 3 & 4 — Europe
    "30":    ("30", "GR", "Greece", "🇬🇷", 12, 12),
    "31":    ("31", "NL", "Netherlands", "🇳🇱", 11, 12),
    "32":    ("32", "BE", "Belgium", "🇧🇪", 10, 11),
    "33":    ("33", "FR", "France", "🇫🇷", 11, 11),
    "34":    ("34", "ES", "Spain", "🇪🇸", 11, 11),
    "350":   ("350", "GI", "Gibraltar", "🇬🇮", 11, 11),
    "351":   ("351", "PT", "Portugal", "🇵🇹", 12, 12),
    "352":   ("352", "LU", "Luxembourg", "🇱🇺", 9, 13),
    "353":   ("353", "IE", "Ireland", "🇮🇪", 10, 12),
    "354":   ("354", "IS", "Iceland", "🇮🇸", 10, 12),
    "355":   ("355", "AL", "Albania", "🇦🇱", 11, 12),
    "356":   ("356", "MT", "Malta", "🇲🇹", 11, 11),
    "357":   ("357", "CY", "Cyprus", "🇨🇾", 11, 11),
    "358":   ("358", "FI", "Finland", "🇫🇮", 9, 13),
    "35818": ("35818", "AX", "Aland Islands", "🇦🇽", 10, 13),
    "359":   ("359", "BG", "Bulgaria", "🇧🇬", 11, 12),
    "36":    ("36", "HU", "Hungary", "🇭🇺", 10, 11),
    "370":   ("370", "LT", "Lithuania", "🇱🇹", 11, 11),
    "371":   ("371", "LV", "Latvia", "🇱🇻", 11, 11),
    "372":   ("372", "EE", "Estonia", "🇪🇪", 10, 12),
    "373":   ("373", "MD", "Moldova", "🇲🇩", 11, 11),
    "374":   ("374", "AM", "Armenia", "🇦🇲", 11, 11),
    "375":   ("375", "BY", "Belarus", "🇧🇾", 12, 12),
    "376":   ("376", "AD", "Andorra", "🇦🇩", 9, 12),
    "377":   ("377", "MC", "Monaco", "🇲🇨", 11, 12),
    "378":   ("378", "SM", "San Marino", "🇸🇲", 11, 13),
    "379":   ("379", "VA", "Vatican City", "🇻🇦", 11, 13),
    "380":   ("380", "UA", "Ukraine", "🇺🇦", 12, 12),
    "381":   ("381", "RS", "Serbia", "🇷🇸", 11, 12),
    "382":   ("382", "ME", "Montenegro", "🇲🇪", 11, 12),
    "383":   ("383", "XK", "Kosovo", "🇽🇰", 11, 12),
    "385":   ("385", "HR", "Croatia", "🇭🇷", 11, 12),
    "386":   ("386", "SI", "Slovenia", "🇸🇮", 11, 11),
    "387":   ("387", "BA", "Bosnia & Herzegovina", "🇧🇦", 11, 12),
    "388":   ("388", "EU", "European Union", "🇪🇺", 10, 15),
    "389":   ("389", "MK", "North Macedonia", "🇲🇰", 11, 11),
    "39":    ("39", "IT", "Italy", "🇮🇹", 10, 13),
    "40":    ("40", "RO", "Romania", "🇷🇴", 11, 11),
    "41":    ("41", "CH", "Switzerland", "🇨🇭", 11, 11),
    "420":   ("420", "CZ", "Czech Republic", "🇨🇿", 12, 12),
    "421":   ("421", "SK", "Slovakia", "🇸🇰", 12, 12),
    "423":   ("423", "LI", "Liechtenstein", "🇱🇮", 10, 12),
    "43":    ("43", "AT", "Austria", "🇦🇹", 9, 15),
    "44":    ("44", "GB", "United Kingdom", "🇬🇧", 11, 12),
    "45":    ("45", "DK", "Denmark", "🇩🇰", 10, 10),
    "46":    ("46", "SE", "Sweden", "🇸🇪", 9, 13),
    "47":    ("47", "NO", "Norway", "🇳🇴", 10, 10),
    "48":    ("48", "PL", "Poland", "🇵🇱", 11, 11),
    "49":    ("49", "DE", "Germany", "🇩🇪", 10, 15),

    # Zone 5 — Latin America & Caribbean
    "500":  ("500", "FK", "Falkland Islands", "🇫🇰", 8, 8),
    "501":  ("501", "BZ", "Belize", "🇧🇿", 10, 10),
    "502":  ("502", "GT", "Guatemala", "🇬🇹", 11, 11),
    "503":  ("503", "SV", "El Salvador", "🇸🇻", 11, 11),
    "504":  ("504", "HN", "Honduras", "🇭🇳", 11, 11),
    "505":  ("505", "NI", "Nicaragua", "🇳🇮", 11, 11),
    "506":  ("506", "CR", "Costa Rica", "🇨🇷", 11, 11),
    "507":  ("507", "PA", "Panama", "🇵🇦", 10, 11),
    "508":  ("508", "PM", "Saint Pierre & Miquelon", "🇵🇲", 9, 9),
    "509":  ("509", "HT", "Haiti", "🇭🇹", 11, 11),
    "51":   ("51", "PE", "Peru", "🇵🇪", 10, 11),
    "52":   ("52", "MX", "Mexico", "🇲🇽", 12, 13),
    "53":   ("53", "CU", "Cuba", "🇨🇺", 10, 10),
    "54":   ("54", "AR", "Argentina", "🇦🇷", 11, 13),
    "55":   ("55", "BR", "Brazil", "🇧🇷", 12, 13),
    "56":   ("56", "CL", "Chile", "🇨🇱", 11, 11),
    "57":   ("57", "CO", "Colombia", "🇨🇴", 12, 12),
    "58":   ("58", "VE", "Venezuela", "🇻🇪", 12, 12),
    "590":  ("590", "GP", "Guadeloupe", "🇬🇵", 12, 12),
    "591":  ("591", "BO", "Bolivia", "🇧🇴", 11, 11),
    "592":  ("592", "GY", "Guyana", "🇬🇾", 10, 10),
    "593":  ("593", "EC", "Ecuador", "🇪🇨", 11, 12),
    "594":  ("594", "GF", "French Guiana", "🇬🇫", 12, 12),
    "595":  ("595", "PY", "Paraguay", "🇵🇾", 11, 12),
    "596":  ("596", "MQ", "Martinique", "🇲🇶", 12, 12),
    "597":  ("597", "SR", "Suriname", "🇸🇷", 9, 10),
    "598":  ("598", "UY", "Uruguay", "🇺🇾", 11, 11),
    "599":  ("599", "CW", "Curacao", "🇨🇼", 10, 11),

    # Zone 6 — Southeast Asia & Oceania
    "60":   ("60", "MY", "Malaysia", "🇲🇾", 10, 12),
    "61":   ("61", "AU", "Australia", "🇦🇺", 11, 11),
    "62":   ("62", "ID", "Indonesia", "🇮🇩", 10, 15),
    "63":   ("63", "PH", "Philippines", "🇵🇭", 11, 12),
    "64":   ("64", "NZ", "New Zealand", "🇳🇿", 10, 12),
    "65":   ("65", "SG", "Singapore", "🇸🇬", 10, 10),
    "66":   ("66", "TH", "Thailand", "🇹🇭", 10, 11),
    "670":  ("670", "TL", "Timor-Leste", "🇹🇱", 10, 11),
    "672":  ("672", "NF", "Norfolk Island", "🇳🇫", 9, 9),
    "673":  ("673", "BN", "Brunei", "🇧🇳", 10, 10),
    "674":  ("674", "NR", "Nauru", "🇳🇷", 10, 10),
    "675":  ("675", "PG", "Papua New Guinea", "🇵🇬", 10, 11),
    "676":  ("676", "TO", "Tonga", "🇹🇴", 8, 10),
    "677":  ("677", "SB", "Solomon Islands", "🇸🇧", 8, 10),
    "678":  ("678", "VU", "Vanuatu", "🇻🇺", 8, 10),
    "679":  ("679", "FJ", "Fiji", "🇫🇯", 10, 10),
    "680":  ("680", "PW", "Palau", "🇵🇼", 10, 10),
    "681":  ("681", "WF", "Wallis & Futuna", "🇼🇫", 9, 9),
    "682":  ("682", "CK", "Cook Islands", "🇨🇰", 8, 8),
    "683":  ("683", "NU", "Niue", "🇳🇺", 7, 10),
    "685":  ("685", "WS", "Samoa", "🇼🇸", 8, 10),
    "686":  ("686", "KI", "Kiribati", "🇰🇮", 8, 11),
    "687":  ("687", "NC", "New Caledonia", "🇳🇨", 9, 9),
    "688":  ("688", "TV", "Tuvalu", "🇹🇻", 8, 9),
    "689":  ("689", "PF", "French Polynesia", "🇵🇫", 11, 11),
    "690":  ("690", "TK", "Tokelau", "🇹🇰", 7, 9),
    "691":  ("691", "FM", "Micronesia", "🇫🇲", 10, 10),
    "692":  ("692", "MH", "Marshall Islands", "🇲🇭", 10, 10),

    # Zone 7 — Russia & Kazakhstan (strictly 11 digits)
    "7":    ("7", "RU", "Russia", "🇷🇺", 11, 11),
    "77":   ("7", "KZ", "Kazakhstan", "🇰🇿", 11, 11),

    # Zone 8 — East Asia
    "81":   ("81", "JP", "Japan", "🇯🇵", 11, 12),
    "82":   ("82", "KR", "South Korea", "🇰🇷", 11, 13),
    "84":   ("84", "VN", "Vietnam", "🇻🇳", 10, 12),
    "850":  ("850", "KP", "North Korea", "🇰🇵", 10, 13),
    "852":  ("852", "HK", "Hong Kong", "🇭🇰", 11, 11),
    "853":  ("853", "MO", "Macau", "🇲🇴", 11, 11),
    "855":  ("855", "KH", "Cambodia", "🇰🇭", 11, 12),
    "856":  ("856", "LA", "Laos", "🇱🇦", 11, 13),
    "86":   ("86", "CN", "China", "🇨🇳", 11, 13),
    "880":  ("880", "BD", "Bangladesh", "🇧🇩", 12, 13),
    "886":  ("886", "TW", "Taiwan", "🇹🇼", 11, 12),

    # Zone 9 — South/West/Central Asia & Middle East
    "90":   ("90", "TR", "Turkey", "🇹🇷", 12, 12),
    "91":   ("91", "IN", "India", "🇮🇳", 12, 12),
    "92":   ("92", "PK", "Pakistan", "🇵🇰", 11, 12),
    "93":   ("93", "AF", "Afghanistan", "🇦🇫", 11, 11),
    "94":   ("94", "LK", "Sri Lanka", "🇱🇰", 11, 11),
    "95":   ("95", "MM", "Myanmar", "🇲🇲", 10, 12),
    "960":  ("960", "MV", "Maldives", "🇲🇻", 10, 10),
    "961":  ("961", "LB", "Lebanon", "🇱🇧", 10, 11),
    "962":  ("962", "JO", "Jordan", "🇯🇴", 11, 12),
    "963":  ("963", "SY", "Syria", "🇸🇾", 11, 12),
    "964":  ("964", "IQ", "Iraq", "🇮🇶", 12, 13),
    "965":  ("965", "KW", "Kuwait", "🇰🇼", 11, 11),
    "966":  ("966", "SA", "Saudi Arabia", "🇸🇦", 12, 12),
    "967":  ("967", "YE", "Yemen", "🇾🇪", 10, 12),
    "968":  ("968", "OM", "Oman", "🇴🇲", 11, 11),
    "970":  ("970", "PS", "Palestine", "🇵🇸", 11, 12),
    "971":  ("971", "AE", "UAE", "🇦🇪", 11, 12),
    "972":  ("972", "IL", "Israel", "🇮🇱", 11, 12),
    "973":  ("973", "BH", "Bahrain", "🇧🇭", 11, 11),
    "974":  ("974", "QA", "Qatar", "🇶🇦", 11, 11),
    "975":  ("975", "BT", "Bhutan", "🇧🇹", 10, 11),
    "976":  ("976", "MN", "Mongolia", "🇲🇳", 11, 11),
    "977":  ("977", "NP", "Nepal", "🇳🇵", 12, 13),
    "98":   ("98", "IR", "Iran", "🇮🇷", 12, 12),
    "992":  ("992", "TJ", "Tajikistan", "🇹🇯", 12, 12),
    "993":  ("993", "TM", "Turkmenistan", "🇹🇲", 11, 11),
    "994":  ("994", "AZ", "Azerbaijan", "🇦🇿", 12, 12),
    "995":  ("995", "GE", "Georgia", "🇬🇪", 12, 12),
    "996":  ("996", "KG", "Kyrgyzstan", "🇰🇬", 12, 12),
    "998":  ("998", "UZ", "Uzbekistan", "🇺🇿", 12, 12),
}

# Multi-prefix aliases -> canonical ITU_COUNTRY_DB key
_PREFIX_ALIAS_MAP: dict[str, str] = {
    # Dominican Republic overlay NPAs
    "1829": "1809",
    "1849": "1809",
    # Puerto Rico overlay NPA
    "1939": "1787",
    # Jamaica overlay NPA
    "1658": "1876",
    # Kazakhstan (+76xx and +77xx)
    "76": "77",
    "77": "77",
}

# Complete list of Canadian NANP area codes (1 + NPA)
_CANADA_NPAS = (
    "204", "226", "236", "249", "250", "263", "289",
    "306", "343", "354", "365", "367", "368", "382", "387",
    "403", "416", "418", "428", "431", "437", "438", "450", "468", "474",
    "506", "514", "519", "548", "579", "581", "584", "587",
    "604", "613", "639", "647", "672", "683",
    "705", "709", "742", "753", "778", "780", "782",
    "807", "819", "825", "867", "873",
    "902", "905", "942",
)
for _npa in _CANADA_NPAS:
    _PREFIX_ALIAS_MAP[f"1{_npa}"] = "CA"

# Build sorted numeric prefix lookup list once (longest prefix first)
_ALL_NUMERIC_PREFIXES: list[tuple[str, str]] = []
for _k in ITU_COUNTRY_DB:
    if _k.isdigit():
        _ALL_NUMERIC_PREFIXES.append((_k, _k))
for _alias, _canon in _PREFIX_ALIAS_MAP.items():
    if _alias not in ITU_COUNTRY_DB:
        _ALL_NUMERIC_PREFIXES.append((_alias, _canon))
_ALL_NUMERIC_PREFIXES.sort(key=lambda item: len(item[0]), reverse=True)

# ISO -> canonical key & upper name -> canonical key for fast reverse lookups
_ISO_TO_KEY: dict[str, str] = {}
_NAME_TO_KEY: dict[str, str] = {}
for _ck, (_dl, _iso, _nm, _fl, _mn, _mx) in ITU_COUNTRY_DB.items():
    _ISO_TO_KEY[_iso.upper()] = _ck
    _NAME_TO_KEY[re.sub(r"[\s\-_]+", " ", _nm.upper()).strip()] = _ck
# Friendly common aliases
_NAME_TO_KEY.update({
    "USA": "1",
    "UNITED STATES OF AMERICA": "1",
    "UK": "44",
    "GREAT BRITAIN": "44",
    "BRITAIN": "44",
    "UNITED ARAB EMIRATES": "971",
    "IVORY COAST": "225",
    "COTE D'IVOIRE": "225",
    "DEMOCRATIC REPUBLIC OF THE CONGO": "243",
    "CONGO DR": "243",
    "DRC": "243",
    "MACEDONIA": "389",
    "CZECHIA": "420",
    "SWAZILAND": "268",
    "EAST TIMOR": "670",
    "BURMA": "95",
    "TURKIYE": "90",
    "HOLLAND": "31",
})


def _clean_digits(num) -> str:
    d = re.sub(r"\D", "", str(num or ""))
    if d.startswith("00") and len(d) > 8:
        d = d[2:]
    return d


def lookup_country_by_key(code_or_name: str, premium_flags: dict | None = None) -> dict | None:
    """Resolve a stored country key (e.g. '39', 'CA', '77', '243', '966 1', 'ITALY', 'IT')
    to {'key', 'dial', 'iso', 'name', 'char', 'id', 'flag_html'}."""
    raw = str(code_or_name or "").strip()
    if not raw:
        return None
    parts = raw.rsplit(" ", 1)
    if len(parts) == 2 and parts[1].isdigit():
        base, suffix = parts[0].strip(), f" {parts[1]}"
    else:
        base, suffix = raw, ""

    pf = premium_flags or {}

    def _pack(key: str, dial: str, iso: str, name: str, char: str, eid: str | None) -> dict:
        fhtml = f'<tg-emoji emoji-id="{eid}">{char}</tg-emoji>' if eid else char
        return {
            "key": key + suffix,
            "base_key": key,
            "dial": dial,
            "iso": iso,
            "name": name + suffix,
            "char": char,
            "id": eid,
            "flag_html": fhtml,
        }

    # 1. Direct match in admin's premium_flags
    for trial in (raw, base):
        if trial in pf:
            fd = pf[trial]
            itu = ITU_COUNTRY_DB.get(trial)
            dial = itu[0] if itu else (trial if trial.isdigit() else "")
            return _pack(
                trial,
                dial,
                fd.get("iso", itu[1] if itu else "XX").upper(),
                fd.get("name", itu[2] if itu else trial),
                fd.get("char", itu[3] if itu else "🏳️"),
                fd.get("id"),
            )

    # 2. Direct match in ITU_COUNTRY_DB (by key, ISO, or country name)
    canon = None
    if base in ITU_COUNTRY_DB:
        canon = base
    elif base in _PREFIX_ALIAS_MAP:
        canon = _PREFIX_ALIAS_MAP[base]
    else:
        up = re.sub(r"[\s\-_]+", " ", base.upper()).strip()
        canon = _ISO_TO_KEY.get(up) or _NAME_TO_KEY.get(up)

    if canon and canon in ITU_COUNTRY_DB:
        dial, iso, name, char, _, _ = ITU_COUNTRY_DB[canon]
        # Borrow custom Telegram emoji ID from premium_flags if available by key or ISO
        eid = None
        if canon in pf:
            eid = pf[canon].get("id")
            char = pf[canon].get("char", char)
            name = pf[canon].get("name", name)
        else:
            for _fc, _fd in pf.items():
                if str(_fd.get("iso", "")).upper() == iso:
                    eid = _fd.get("id")
                    char = _fd.get("char", char)
                    break
        return _pack(canon, dial, iso, name, char, eid)

    return None


def detect_country_from_number(num: str, premium_flags: dict | None = None) -> dict | None:
    """Accurately detect country info from a phone number using ITU-T E.164 rules
    combined with admin premium_flags custom emojis.

    Returns dict: {'key', 'dial', 'iso', 'name', 'char', 'id', 'flag_html', 'min_len', 'max_len'}
    or None if no valid country dial code matches.
    """
    digits = _clean_digits(num)
    if len(digits) < 7 or len(digits) > 15:
        return None

    pf = premium_flags or {}

    # 1. Check ITU-T E.164 prefixes (longest first, includes NANP CA/Caribbean & KZ 76/77)
    for prefix, canon_key in _ALL_NUMERIC_PREFIXES:
        if digits.startswith(prefix):
            dial, iso, name, char, min_l, max_l = ITU_COUNTRY_DB[canon_key]
            # Borrow Telegram custom emoji ID / custom name from premium_flags if present
            eid = None
            pf_entry = pf.get(canon_key) or pf.get(prefix)
            if not pf_entry:
                for _fc, _fd in pf.items():
                    if str(_fd.get("iso", "")).upper() == iso:
                        pf_entry = _fd
                        break
            if pf_entry:
                eid = pf_entry.get("id")
                char = pf_entry.get("char") or char
                # Keep accurate ITU name for Kazakhstan/Canada/DR Congo even if shared dial
                if str(pf_entry.get("iso", "")).upper() == iso and pf_entry.get("name"):
                    name = pf_entry["name"]
            fhtml = f'<tg-emoji emoji-id="{eid}">{char}</tg-emoji>' if eid else char
            return {
                "key": canon_key,
                "dial": dial,
                "iso": iso,
                "name": name,
                "char": char,
                "id": eid,
                "flag_html": fhtml,
                "min_len": min_l,
                "max_len": max_l,
            }

    # 2. Fallback: admin-added custom numeric keys in premium_flags not in ITU_COUNTRY_DB
    if pf:
        for fc in sorted((k for k in pf if str(k).isdigit()), key=len, reverse=True):
            if digits.startswith(fc):
                fd = pf[fc]
                char = fd.get("char", "🌍")
                eid = fd.get("id")
                return {
                    "key": fc,
                    "dial": fc,
                    "iso": fd.get("iso", "XX").upper(),
                    "name": fd.get("name", fc),
                    "char": char,
                    "id": eid,
                    "flag_html": f'<tg-emoji emoji-id="{eid}">{char}</tg-emoji>' if eid else char,
                    "min_len": 7,
                    "max_len": 15,
                }

    return None


# ---------------------------------------------------------------------------
# Smart Phone Number Validation & Cleaning
# ---------------------------------------------------------------------------
_RE_INVISIBLE = re.compile(r"[\u200b-\u200f\u202a-\u202e\ufeff\u00a0]")
_RE_DATE_LIKE = re.compile(
    r"(?:\b\d{4}[-/\.]\d{1,2}[-/\.]\d{1,2}\b|\b\d{1,2}[-/\.]\d{1,2}[-/\.]\d{2,4}\b|\b\d{1,2}:\d{2}(?::\d{2})?\b)"
)
_RE_URL_OR_EMAIL = re.compile(r"(?:https?://\S+|www\.\S+|\S+@\S+\.\S+)", re.I)
_RE_IPV4 = re.compile(r"^\d{1,3}\.\d{1,3}\.\d{1,3}\.\d{1,3}$")
_RE_SCI_NUM = re.compile(r"^\s*\+?(\d+(?:\.\d+)?)[eE]\+?(\d+)\s*$")
_RE_FLOAT_ZERO = re.compile(r"^\s*\+?(\d+)\.0+\s*$")
_RE_NONZERO_DEC = re.compile(r"^\s*[-+]?\d+\.\d*[1-9]\d*\s*$")
_RE_PHONE_TOKEN = re.compile(r"(?<![A-Za-z0-9])(?:\+|00)?\d[\d\s\-\(\)\.]{6,19}\d(?![A-Za-z0-9])")

_PHONE_HEADER_KW = {
    "number", "numbers", "phone", "phones", "phonenumber", "phone_number", "phone number",
    "mobile", "mobilenumber", "mobile_number", "mobile number", "msisdn", "tel", "telephone",
    "num", "nums", "did", "cli", "destination", "dest", "contact", "sim", "whatsapp",
    "номер", "телефон", "رقم", "নাম্বার", "ফোন",
}
_NON_PHONE_HEADER_KW = {
    "id", "uid", "user_id", "userid", "chat_id", "chatid", "sn", "sr", "sl", "no", "index",
    "row", "date", "time", "datetime", "timestamp", "created", "created_at", "updated",
    "updated_at", "expire", "expires", "expiry", "price", "rate", "cost", "fee", "balance",
    "amount", "payout", "revenue", "profit", "otp", "code", "pin", "token", "key", "status",
    "state", "range", "country", "country_name", "country_code", "iso", "operator", "carrier",
    "network", "service", "app", "name", "username", "first_name", "last_name", "email",
    "user", "message", "msg", "sms", "text", "body", "sender", "from", "count", "total",
    "limit", "shares", "used", "remark", "note", "notes", "comment",
}

SUPPORTED_UPLOAD_EXTS = {
    ".txt", ".csv", ".tsv", ".xlsx", ".xlsm", ".xls", ".ods",
    ".json", ".jsonl", ".ndjson", ".xml", ".html", ".htm",
    ".docx", ".vcf", ".rtf", ".log", ".dat", ".list", ".lst", ".zip",
}
BLOCKED_BINARY_EXTS = {
    ".jpg", ".jpeg", ".png", ".gif", ".webp", ".bmp", ".ico", ".svg",
    ".mp4", ".mov", ".avi", ".mkv", ".webm", ".mp3", ".wav", ".ogg", ".m4a", ".flac",
    ".pdf", ".exe", ".dll", ".apk", ".dmg", ".bin", ".db", ".sqlite", ".sqlite3",
    ".gz", ".tar", ".rar", ".7z", ".bz2", ".xz",
}


def is_supported_upload_filename(filename: str) -> tuple[bool, str]:
    """Return (is_ok, ext_lower). Allows all known number formats and extensionless text files;
    blocks obvious media/archive/executable/database binary formats."""
    name = str(filename or "").strip()
    _, ext = os.path.splitext(name.lower())
    if ext in BLOCKED_BINARY_EXTS:
        return False, ext
    if ext in SUPPORTED_UPLOAD_EXTS or ext == "":
        return True, ext or ".txt"
    # Allow unknown non-media extensions as plain text fallback if short alphanumeric
    if re.fullmatch(r"\.[a-z0-9]{1,6}", ext):
        return True, ext
    return False, ext


def parse_phone_candidate(raw_val, premium_flags: dict | None = None, strict_len: bool = True) -> str | None:
    """Validate and normalize a single cell/token into '+<digits>' or None.

    Rejects dates, prices, IDs, timestamps, IP addresses, emails, URLs, and strings
    that do not match a real ITU-T E.164 country dial code + valid length.
    """
    if raw_val is None:
        return None
    if isinstance(raw_val, bool):
        return None
    if isinstance(raw_val, int):
        s = str(raw_val)
    elif isinstance(raw_val, float):
        if raw_val <= 0 or raw_val != int(raw_val):
            return None
        s = str(int(raw_val))
    else:
        s = _RE_INVISIBLE.sub("", str(raw_val)).strip()
        if not s:
            return None
        # Strip surrounding quotes
        if len(s) >= 2 and s[0] == s[-1] and s[0] in ("'", '"'):
            s = s[1:-1].strip()
        if not s:
            return None

        # Handle Excel scientific notation (e.g. 3.93204228143E+11)
        m_sci = _RE_SCI_NUM.match(s)
        if m_sci:
            try:
                d_val = Decimal(s)
                if d_val <= 0 or d_val != d_val.to_integral_value():
                    return None
                s = str(int(d_val))
            except (InvalidOperation, ValueError, OverflowError):
                return None
        else:
            # Handle Excel float '.0' (e.g. '447781518228.0')
            m_fl = _RE_FLOAT_ZERO.match(s)
            if m_fl:
                s = m_fl.group(1)
            elif _RE_NONZERO_DEC.match(s):
                # Decimal price/rate like 0.05 or 12.50 — never a phone number
                return None

        # Reject dates/timestamps/URLs/emails/IPs
        if _RE_IPV4.match(s) or _RE_DATE_LIKE.search(s) or _RE_URL_OR_EMAIL.search(s):
            return None

        # Reject if it contains letters (unless simple tel: / + prefix)
        s_chk = re.sub(r"^(?:tel|phone|mob|mobile|num|number)\s*[:=]\s*", "", s, flags=re.I)
        if re.search(r"[A-Za-z]", s_chk):
            return None
        s = s_chk

    digits = _clean_digits(s)
    if len(digits) < 7 or len(digits) > 15:
        return None

    # Reject all-same-digit placeholders like 0000000000 or 99999999999
    if len(set(digits)) == 1:
        return None

    info = detect_country_from_number(digits, premium_flags)
    if not info:
        return None

    if strict_len:
        # Strict length for +1 (always 11) and +7 (always 11) eliminates Unix ms timestamps
        # (13 digits starting with 17...) and short numeric IDs (7-10 digits starting with 1/7).
        if info["dial"] in ("1", "7"):
            if len(digits) != 11:
                return None
        else:
            # Allow +/-1 digit tolerance around ITU min/max for carrier/virtual variations
            lo = max(7, info["min_len"] - 1)
            hi = min(15, info["max_len"] + 1)
            if not (lo <= len(digits) <= hi):
                return None

    return "+" + digits


# ---------------------------------------------------------------------------
# Format-Specific Readers (all return rows: list[list[str]] or lines: list[str])
# ---------------------------------------------------------------------------
def _decode_bytes(data: bytes) -> str:
    if data.startswith(b"\xff\xfe") or data.startswith(b"\xfe\xff"):
        try:
            return data.decode("utf-16")
        except Exception:
            pass
    for enc in ("utf-8-sig", "utf-8", "cp1252", "latin-1"):
        try:
            return data.decode(enc)
        except Exception:
            continue
    return data.decode("utf-8", errors="ignore")


def _col_letters_to_idx(ref: str) -> int:
    col = 0
    for ch in ref:
        if "A" <= ch <= "Z":
            col = col * 26 + (ord(ch) - 64)
        elif "a" <= ch <= "z":
            col = col * 26 + (ord(ch) - 96)
        else:
            break
    return max(0, col - 1)


def _read_xlsx_rows(data: bytes) -> list[list[str]]:
    """Fast stdlib XLSX/XLSM reader (handles sharedStrings, inlineStr, sparse cells,
    and multiple sheets). Falls back to openpyxl if needed."""
    rows: list[list[str]] = []
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as zf:
            names = zf.namelist()
            shared: list[str] = []
            ss_name = next((n for n in names if n.lower() == "xl/sharedstrings.xml"), None)
            if ss_name:
                root = ET.fromstring(zf.read(ss_name))
                for si in root.iter():
                    if si.tag.endswith("}si") or si.tag == "si":
                        parts = []
                        for t in si.iter():
                            if (t.tag.endswith("}t") or t.tag == "t") and t.text:
                                parts.append(t.text)
                        shared.append("".join(parts))

            sheet_names = sorted(
                n for n in names
                if re.match(r"^xl/worksheets/sheet\d+\.xml$", n, re.I)
            )
            if not sheet_names:
                sheet_names = sorted(
                    n for n in names
                    if n.lower().startswith("xl/worksheets/") and n.lower().endswith(".xml")
                )

            for sh in sheet_names:
                root = ET.fromstring(zf.read(sh))
                for row_el in root.iter():
                    if not (row_el.tag.endswith("}row") or row_el.tag == "row"):
                        continue
                    row_map: dict[int, str] = {}
                    next_col = 0
                    for c_el in row_el:
                        if not (c_el.tag.endswith("}c") or c_el.tag == "c"):
                            continue
                        ref = c_el.attrib.get("r", "")
                        col_idx = _col_letters_to_idx(ref) if ref else next_col
                        next_col = col_idx + 1
                        ctype = c_el.attrib.get("t", "")
                        val = ""
                        if ctype == "inlineStr":
                            parts = []
                            for t in c_el.iter():
                                if (t.tag.endswith("}t") or t.tag == "t") and t.text:
                                    parts.append(t.text)
                            val = "".join(parts)
                        else:
                            v_el = None
                            for child in c_el:
                                if child.tag.endswith("}v") or child.tag == "v":
                                    v_el = child
                                    break
                            if v_el is not None and v_el.text is not None:
                                raw_v = v_el.text
                                if ctype == "s":
                                    try:
                                        val = shared[int(raw_v)]
                                    except (ValueError, IndexError):
                                        val = raw_v
                                else:
                                    val = raw_v
                        if val != "":
                            row_map[col_idx] = val
                    if row_map:
                        max_c = max(row_map.keys())
                        rows.append([row_map.get(i, "") for i in range(max_c + 1)])
        if rows:
            return rows
    except Exception:
        pass

    # Fallback: openpyxl if installed
    try:
        import openpyxl  # type: ignore
        wb = openpyxl.load_workbook(io.BytesIO(data), read_only=True, data_only=True)
        try:
            for ws in wb.worksheets:
                for r in ws.iter_rows(values_only=True):
                    vals = ["" if v is None else str(v) for v in r]
                    if any(v.strip() for v in vals):
                        rows.append(vals)
        finally:
            wb.close()
    except Exception:
        pass
    return rows


def _read_ods_rows(data: bytes) -> list[list[str]]:
    """Stdlib OpenDocument Spreadsheet (.ods) reader."""
    rows: list[list[str]] = []
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as zf:
            if "content.xml" not in zf.namelist():
                return rows
            root = ET.fromstring(zf.read("content.xml"))
            for tr in root.iter():
                if not tr.tag.endswith("}table-row"):
                    continue
                row: list[str] = []
                for tc in tr:
                    if not tc.tag.endswith("}table-cell"):
                        continue
                    rep = 1
                    for ak, av in tc.attrib.items():
                        if ak.endswith("}number-columns-repeated"):
                            try:
                                rep = min(int(av), 32)
                            except ValueError:
                                rep = 1
                    val = ""
                    for ak, av in tc.attrib.items():
                        if ak.endswith("}value") and av:
                            val = av
                            break
                    if not val:
                        parts = [el.text for el in tc.iter() if el.text]
                        val = " ".join(p.strip() for p in parts if p.strip())
                    if val:
                        row.extend([val] * rep)
                    else:
                        row.extend([""] * min(rep, 4))
                if any(c.strip() for c in row):
                    rows.append(row)
    except Exception:
        pass
    return rows


def _read_docx_lines(data: bytes) -> list[str]:
    """Stdlib Word (.docx) paragraph & table cell reader."""
    lines: list[str] = []
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as zf:
            if "word/document.xml" not in zf.namelist():
                return lines
            root = ET.fromstring(zf.read("word/document.xml"))
            for p in root.iter():
                if p.tag.endswith("}p"):
                    parts = [t.text for t in p.iter() if t.tag.endswith("}t") and t.text]
                    line = "".join(parts).strip()
                    if line:
                        lines.append(line)
    except Exception:
        pass
    return lines


def _read_html_xml_rows(text: str) -> tuple[list[list[str]], list[str]]:
    """Extract table rows from HTML or Excel SpreadsheetML XML; returns (rows, fallback_lines)."""
    rows: list[list[str]] = []
    # Excel 2003 XML SpreadsheetML (<Row><Cell><Data>)
    if "<Worksheet" in text or "<Row" in text:
        try:
            root = ET.fromstring(text.encode("utf-8", errors="ignore"))
            for r_el in root.iter():
                if r_el.tag.endswith("}Row") or r_el.tag == "Row":
                    vals = []
                    for c_el in r_el:
                        if c_el.tag.endswith("}Cell") or c_el.tag == "Cell":
                            parts = [d.text for d in c_el.iter() if (d.tag.endswith("}Data") or d.tag == "Data") and d.text]
                            vals.append("".join(parts).strip())
                    if any(vals):
                        rows.append(vals)
            if rows:
                return rows, []
        except Exception:
            pass

    if BeautifulSoup is not None:
        try:
            soup = BeautifulSoup(text, "html.parser")
            for tr in soup.find_all("tr"):
                cells = [td.get_text(" ", strip=True) for td in tr.find_all(["td", "th"])]
                if any(cells):
                    rows.append(cells)
            if rows:
                return rows, []
            plain = soup.get_text("\n")
            return [], plain.splitlines()
        except Exception:
            pass

    # Regex fallback for HTML/XML without BeautifulSoup
    plain = re.sub(r"<[^>]+>", "\n", text)
    return [], plain.splitlines()


def _read_xls_rows(data: bytes) -> tuple[list[list[str]], list[str]]:
    """Handle legacy .xls (which may be real OLE2 BIFF8, XLSX, HTML table, XML, or TSV)."""
    if data.startswith(b"PK\x03\x04"):
        return _read_xlsx_rows(data), []

    head_lstrip = data[:512].lstrip()
    if head_lstrip.startswith(b"<"):
        return _read_html_xml_rows(_decode_bytes(data))

    if data.startswith(b"\xd0\xcf\x11\xe0"):
        try:
            import xlrd  # type: ignore
            wb = xlrd.open_workbook(file_contents=data)
            rows: list[list[str]] = []
            for sh in wb.sheets():
                for r_idx in range(sh.nrows):
                    vals = []
                    for c_idx in range(sh.ncols):
                        cell = sh.cell(r_idx, c_idx)
                        v = cell.value
                        if cell.ctype == xlrd.XL_CELL_NUMBER and isinstance(v, float) and v == int(v):
                            vals.append(str(int(v)))
                        elif v is None:
                            vals.append("")
                        else:
                            vals.append(str(v))
                    if any(x.strip() for x in vals):
                        rows.append(vals)
            if rows:
                return rows, []
        except Exception:
            pass

    # Fallback: treat as delimited/text
    text = _decode_bytes(data)
    return _read_delimited_rows(text), []


def _read_delimited_rows(text: str, forced_delim: str | None = None) -> list[list[str]]:
    """Parse CSV/TSV/semicolon/pipe delimited text into rows."""
    sample_lines = [ln for ln in text.splitlines()[:25] if ln.strip()]
    if not sample_lines:
        return []
    delim = forced_delim
    if not delim:
        sample = "\n".join(sample_lines)
        try:
            dialect = csv.Sniffer().sniff(sample, delimiters=",;\t|")
            delim = dialect.delimiter
        except Exception:
            counts = {d: sum(ln.count(d) for ln in sample_lines) for d in (",", ";", "\t", "|")}
            best_d, best_c = max(counts.items(), key=lambda x: x[1])
            delim = best_d if best_c >= max(1, len(sample_lines) // 2) else ","
    rows: list[list[str]] = []
    try:
        reader = csv.reader(io.StringIO(text), delimiter=delim)
        for r in reader:
            if any(str(c).strip() for c in r):
                rows.append([str(c).strip() for c in r])
    except Exception:
        for ln in text.splitlines():
            if ln.strip():
                rows.append([c.strip() for c in ln.split(delim)])
    return rows


def _extract_from_json_obj(obj, premium_flags: dict | None, out: list[str]) -> None:
    """Recursively extract phone numbers from JSON dicts/lists, preferring phone keys."""
    if isinstance(obj, dict):
        # First check if any key looks explicitly like a phone number key
        phone_vals = []
        nested_containers = []
        other_scalars = []
        for k, v in obj.items():
            kl = re.sub(r"[\s\-]+", "_", str(k).lower().strip())
            if isinstance(v, (dict, list)):
                nested_containers.append(v)
            elif kl in _PHONE_HEADER_KW or any(pk in kl for pk in ("phone", "number", "msisdn", "mobile")):
                if kl not in _NON_PHONE_HEADER_KW:
                    phone_vals.append(v)
            elif kl not in _NON_PHONE_HEADER_KW:
                other_scalars.append(v)

        found_here = False
        for pv in phone_vals:
            cand = parse_phone_candidate(pv, premium_flags)
            if cand:
                out.append(cand)
                found_here = True
        if not found_here and not nested_containers:
            for ov in other_scalars:
                cand = parse_phone_candidate(ov, premium_flags)
                if cand:
                    out.append(cand)
        for nc in nested_containers:
            _extract_from_json_obj(nc, premium_flags, out)
    elif isinstance(obj, list):
        for item in obj:
            if isinstance(item, (dict, list)):
                _extract_from_json_obj(item, premium_flags, out)
            else:
                cand = parse_phone_candidate(item, premium_flags)
                if cand:
                    out.append(cand)


def _extract_from_tabular_rows(rows: list[list[str]], premium_flags: dict | None) -> tuple[list[str], int]:
    """Intelligently select phone-number column(s) from tabular rows and extract ONLY numbers.
    Returns (numbers_list, skipped_non_number_rows)."""
    if not rows:
        return [], 0

    max_cols = max(len(r) for r in rows)
    if max_cols == 1:
        # Single-column sheet/CSV: parse every cell cleanly
        nums: list[str] = []
        skipped = 0
        for r in rows:
            cell = r[0] if r else ""
            cand = parse_phone_candidate(cell, premium_flags)
            if cand:
                nums.append(cand)
            else:
                # Could be a single cell with mixed text containing a number (e.g. "Italy: +393204228143")
                found_inline = _extract_phone_tokens_from_line(cell, premium_flags)
                if found_inline:
                    nums.extend(found_inline)
                elif str(cell).strip():
                    skipped += 1
        return nums, skipped

    # Detect header row within first 5 rows
    header_row_idx = -1
    explicit_phone_cols: set[int] = set()
    blocked_cols: set[int] = set()

    for idx in range(min(5, len(rows))):
        r = rows[idx]
        row_phone_cols = set()
        row_blocked_cols = set()
        for ci, cell in enumerate(r):
            norm = re.sub(r"[\s\-]+", "_", str(cell).strip().lower()).strip("_")
            norm_sp = norm.replace("_", " ")
            if not norm:
                continue
            if norm in _PHONE_HEADER_KW or norm_sp in _PHONE_HEADER_KW:
                row_phone_cols.add(ci)
            elif any(kw in norm for kw in ("phone", "msisdn", "mobile", "number")) and norm not in _NON_PHONE_HEADER_KW:
                row_phone_cols.add(ci)
            elif norm in _NON_PHONE_HEADER_KW or norm_sp in _NON_PHONE_HEADER_KW:
                row_blocked_cols.add(ci)
        if row_phone_cols or len(row_blocked_cols) >= 2:
            header_row_idx = idx
            explicit_phone_cols = row_phone_cols
            blocked_cols = row_blocked_cols - row_phone_cols
            break

    data_rows = rows[header_row_idx + 1:] if header_row_idx >= 0 else rows
    if not data_rows:
        return [], len(rows)

    # Score columns on sample (up to 300 rows for instant speed on huge spreadsheets)
    sample = data_rows[:300]
    col_valid = Counter()
    col_nonempty = Counter()
    for r in sample:
        for ci, cell in enumerate(r):
            if str(cell).strip():
                col_nonempty[ci] += 1
                if parse_phone_candidate(cell, premium_flags):
                    col_valid[ci] += 1

    # Choose target columns
    selected_cols: list[int] = []
    if explicit_phone_cols:
        # Use explicit phone header columns that actually have phone numbers
        selected_cols = [c for c in sorted(explicit_phone_cols) if col_valid[c] > 0]

    if not selected_cols:
        # Score all non-blocked columns by phone hit ratio
        for ci in range(max_cols):
            if ci in blocked_cols:
                continue
            ne = col_nonempty[ci]
            vc = col_valid[ci]
            if ne > 0 and vc > 0:
                ratio = vc / ne
                if ratio >= 0.35 or (vc >= 3 and ratio >= 0.20):
                    selected_cols.append(ci)

    # Final fallback: if still nothing (e.g. a phone column had a weird header like "ID" containing real numbers)
    if not selected_cols:
        best_ci = -1
        best_vc = 0
        for ci in range(max_cols):
            if col_valid[ci] > best_vc:
                best_vc = col_valid[ci]
                best_ci = ci
        if best_ci >= 0 and best_vc > 0:
            selected_cols = [best_ci]

    nums = []
    skipped = (header_row_idx + 1) if header_row_idx >= 0 else 0
    if selected_cols:
        for r in data_rows:
            row_hit = False
            for ci in selected_cols:
                if ci < len(r):
                    cand = parse_phone_candidate(r[ci], premium_flags)
                    if cand:
                        nums.append(cand)
                        row_hit = True
            if not row_hit:
                # Fallback scan if a single row had its number shifted
                for ci in selected_cols:
                    if ci < len(r):
                        inline = _extract_phone_tokens_from_line(r[ci], premium_flags)
                        if inline:
                            nums.extend(inline)
                            row_hit = True
            if not row_hit and any(str(c).strip() for c in r):
                skipped += 1
    else:
        # Nothing matched cleanly column-wise — scan every cell for embedded phone tokens
        for r in data_rows:
            row_hit = False
            for cell in r:
                inline = _extract_phone_tokens_from_line(cell, premium_flags)
                if inline:
                    nums.extend(inline)
                    row_hit = True
            if not row_hit and any(str(c).strip() for c in r):
                skipped += 1

    return nums, skipped


def _extract_phone_tokens_from_line(line: str, premium_flags: dict | None) -> list[str]:
    """Extract valid phone numbers embedded inside a free-form text line."""
    s = _RE_INVISIBLE.sub("", str(line or "")).strip()
    if not s:
        return []
    # Fast path: whole line is a number
    whole = parse_phone_candidate(s, premium_flags)
    if whole:
        return [whole]

    # Strip URLs, emails, dates, and times before scanning tokens
    cleaned = _RE_URL_OR_EMAIL.sub(" ", s)
    cleaned = _RE_DATE_LIKE.sub(" ", cleaned)
    found: list[str] = []
    for m in _RE_PHONE_TOKEN.finditer(cleaned):
        cand = parse_phone_candidate(m.group(0), premium_flags)
        if cand:
            found.append(cand)
    return found


def _extract_from_plain_text(text: str, premium_flags: dict | None) -> tuple[list[str], int]:
    """Smart plain-text parser: detects if the TXT actually has CSV/TSV/pipe columns
    and routes to tabular extraction, otherwise extracts numbers line-by-line."""
    lines = [ln for ln in text.splitlines() if ln.strip()]
    if not lines:
        return [], 0

    # Check if plain text is actually delimited (e.g. "1,Italy,+393204228143" or tab-separated)
    sample = lines[:20]
    for delim in ("\t", ",", ";", "|"):
        hits = sum(1 for ln in sample if delim in ln)
        if hits >= max(2, int(len(sample) * 0.6)):
            rows = _read_delimited_rows(text, forced_delim=delim)
            if rows and max(len(r) for r in rows) >= 2:
                nums, skipped = _extract_from_tabular_rows(rows, premium_flags)
                if nums:
                    return nums, skipped

    nums = []
    skipped = 0
    for ln in lines:
        found = _extract_phone_tokens_from_line(ln, premium_flags)
        if found:
            nums.extend(found)
        else:
            skipped += 1
    return nums, skipped


def extract_numbers_from_upload(
    filename: str,
    file_bytes: bytes,
    premium_flags: dict | None = None,
) -> dict:
    """Parse any uploaded number file and return structured extraction + country breakdown.

    Returns:
        {
            "format": "XLSX" | "CSV" | "TXT" | ...,
            "numbers": ["+393204228143", ...],         # deduplicated, clean E.164
            "raw_count": int,                          # before deduplication
            "dups_in_file": int,
            "skipped_non_numbers": int,
            "country_groups": [                        # sorted by count desc
                {
                    "key": "39",
                    "dial": "39",
                    "iso": "IT",
                    "name": "Italy",
                    "char": "🇮🇹",
                    "id": "5291826830284709120" | None,
                    "flag_html": "<tg-emoji ...>🇮🇹</tg-emoji>" | "🇮🇹",
                    "numbers": ["+393204228143", ...],
                },
                ...
            ],
        }
    """
    _, ext = os.path.splitext(str(filename or "").strip().lower())
    raw_nums: list[str] = []
    skipped = 0
    fmt = (ext.lstrip(".").upper() or "TXT")

    if ext in (".xlsx", ".xlsm"):
        fmt = "XLSX"
        rows = _read_xlsx_rows(file_bytes)
        raw_nums, skipped = _extract_from_tabular_rows(rows, premium_flags)
    elif ext == ".xls":
        fmt = "XLS"
        rows, lines = _read_xls_rows(file_bytes)
        if rows:
            raw_nums, skipped = _extract_from_tabular_rows(rows, premium_flags)
        elif lines:
            raw_nums, skipped = _extract_from_plain_text("\n".join(lines), premium_flags)
    elif ext == ".ods":
        fmt = "ODS"
        rows = _read_ods_rows(file_bytes)
        raw_nums, skipped = _extract_from_tabular_rows(rows, premium_flags)
    elif ext == ".csv":
        fmt = "CSV"
        rows = _read_delimited_rows(_decode_bytes(file_bytes))
        raw_nums, skipped = _extract_from_tabular_rows(rows, premium_flags)
    elif ext == ".tsv":
        fmt = "TSV"
        rows = _read_delimited_rows(_decode_bytes(file_bytes), forced_delim="\t")
        raw_nums, skipped = _extract_from_tabular_rows(rows, premium_flags)
    elif ext in (".json", ".jsonl", ".ndjson"):
        fmt = "JSON"
        txt = _decode_bytes(file_bytes).strip()
        parsed_any = False
        try:
            obj = json.loads(txt)
            _extract_from_json_obj(obj, premium_flags, raw_nums)
            parsed_any = True
        except Exception:
            # Try JSON Lines (one JSON object per line)
            for ln in txt.splitlines():
                ln = ln.strip()
                if not ln:
                    continue
                try:
                    _extract_from_json_obj(json.loads(ln), premium_flags, raw_nums)
                    parsed_any = True
                except Exception:
                    pass
        if not parsed_any:
            raw_nums, skipped = _extract_from_plain_text(txt, premium_flags)
    elif ext in (".xml", ".html", ".htm"):
        fmt = ext.lstrip(".").upper()
        rows, lines = _read_html_xml_rows(_decode_bytes(file_bytes))
        if rows:
            raw_nums, skipped = _extract_from_tabular_rows(rows, premium_flags)
        elif lines:
            raw_nums, skipped = _extract_from_plain_text("\n".join(lines), premium_flags)
    elif ext == ".docx":
        fmt = "DOCX"
        lines = _read_docx_lines(file_bytes)
        raw_nums, skipped = _extract_from_plain_text("\n".join(lines), premium_flags)
    elif ext == ".vcf":
        fmt = "VCF"
        txt = _decode_bytes(file_bytes)
        for ln in txt.splitlines():
            if ln.upper().startswith("TEL") and ":" in ln:
                val = ln.split(":", 1)[1].strip()
                cand = parse_phone_candidate(val, premium_flags)
                if cand:
                    raw_nums.append(cand)
                else:
                    skipped += 1
        if not raw_nums:
            raw_nums, skipped = _extract_from_plain_text(txt, premium_flags)
    elif ext == ".rtf":
        fmt = "RTF"
        txt = _decode_bytes(file_bytes)
        txt = re.sub(r"\\[a-zA-Z]+\d*\s?|[{}]", "\n", txt)
        raw_nums, skipped = _extract_from_plain_text(txt, premium_flags)
    elif ext == ".zip":
        fmt = "ZIP"
        max_uncompressed = 25 * 1024 * 1024  # 25 MB safety cap
        read_bytes_total = 0
        try:
            with zipfile.ZipFile(io.BytesIO(file_bytes)) as zf:
                for info in zf.infolist():
                    if info.is_dir() or info.filename.startswith("__MACOSX/"):
                        continue
                    ok_inner, inner_ext = is_supported_upload_filename(info.filename)
                    if not ok_inner or inner_ext == ".zip":
                        continue
                    if info.file_size > max_uncompressed or (read_bytes_total + info.file_size) > max_uncompressed:
                        continue
                    inner_bytes = zf.read(info.filename)
                    read_bytes_total += len(inner_bytes)
                    sub = extract_numbers_from_upload(info.filename, inner_bytes, premium_flags)
                    raw_nums.extend(sub["numbers"])
                    skipped += sub["skipped_non_numbers"]
        except Exception:
            pass
    else:
        # .txt or any other plain-text format (also auto-detect ZIP-based XLSX misnamed as .txt)
        if file_bytes.startswith(b"PK\x03\x04"):
            rows = _read_xlsx_rows(file_bytes)
            if rows:
                fmt = "XLSX"
                raw_nums, skipped = _extract_from_tabular_rows(rows, premium_flags)
        if not raw_nums:
            fmt = "TXT" if ext in ("", ".txt") else fmt
            raw_nums, skipped = _extract_from_plain_text(_decode_bytes(file_bytes), premium_flags)

    # Deduplicate preserving order
    seen: set[str] = set()
    clean_nums: list[str] = []
    dups = 0
    for n in raw_nums:
        d = _clean_digits(n)
        if not d:
            continue
        if d in seen:
            dups += 1
            continue
        seen.add(d)
        clean_nums.append("+" + d)

    # Group by detected country
    groups_map: dict[str, dict] = {}
    for n in clean_nums:
        info = detect_country_from_number(n, premium_flags)
        if info:
            ck = info["key"]
            if ck not in groups_map:
                groups_map[ck] = {
                    "key": ck,
                    "dial": info["dial"],
                    "iso": info["iso"],
                    "name": info["name"],
                    "char": info["char"],
                    "id": info["id"],
                    "flag_html": info["flag_html"],
                    "numbers": [],
                }
            groups_map[ck]["numbers"].append(n)
        else:
            if "UNKNOWN" not in groups_map:
                groups_map["UNKNOWN"] = {
                    "key": "UNKNOWN",
                    "dial": "",
                    "iso": "XX",
                    "name": "Unknown",
                    "char": "🌍",
                    "id": None,
                    "flag_html": "🌍",
                    "numbers": [],
                }
            groups_map["UNKNOWN"]["numbers"].append(n)

    country_groups = sorted(groups_map.values(), key=lambda g: len(g["numbers"]), reverse=True)

    return {
        "format": fmt,
        "numbers": clean_nums,
        "raw_count": len(raw_nums),
        "dups_in_file": dups,
        "skipped_non_numbers": skipped,
        "country_groups": country_groups,
    }
