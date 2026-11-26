# Import field mapping

What the file parsers (`app/importer`) read from an uploaded file and where each
value is meant to go. Anything not listed under "Imported" is never read.

Targets:

| Target | Holds |
|---|---|
| `vault.client_identity` | ID number, first name, last name, phone, e-mail, address, date of birth (all encrypted) |
| `vault.policy_identity` | policy / account number (encrypted), managing company |
| `analytics.client_profile` | age (computed from the date of birth at import; the date itself stays in the vault), gender, marital status, number of children |
| `analytics.policies` | product type, managing company, status, balance, monthly deposit, deposit fee %, accumulation fee %, investment track, join month, join year |
| `analytics.coverages` | coverage type, amount |
| agency user mapping | the agent licence number is used only to assign the client to an agency user; it is not stored in analytics |

Rules applied (docs/llm-guidelines.md): employer name and ID, city, exact dates,
free text and health / medical underwriting never reach analytics. Employer and
health fields are not imported at all. The city is kept only inside the
encrypted address.

The parsers return a `ParseResult` (`app/importer/model.py`). Turning the date
of birth into an age and the join date into month + year is the job of the
import service that writes to the database, not of the parsers.

---

## Mislaka holdings XML (ממשק אחזקות, version 009)

Source: the four XSDs in `docs/specs/mislaka` (insurance companies, provident
funds, new pension funds, old pension funds) and the field dictionary
`holdings_interface_v9-7-7_1.xlsx`. The four schemas have the same structure;
they differ in which elements are mandatory or nillable.

Paths are relative to `Mimshak/YeshutYatzran/Mutzarim/Mutzar` unless they start
with `YeshutYatzran`. `HP` = `HeshbonotOPolisot/HeshbonOPolisa`, `PT` = `HP/PirteiTaktziv`.

### Imported

| Element (path) | Meaning (dictionary) | Target | Column | Transform |
|---|---|---|---|---|
| `YeshutYatzran/SHEM-YATZRAN` | שם יצרן | vault + analytics | `vault.policy_identity.managing_company`, `analytics.policies.managing_company` | trimmed, as given |
| `NetuneiMutzar/YeshutLakoach/MISPAR-ZIHUY-LAKOACH` | מספר מזהה לקוח | vault | `client_identity` id number | only when `SUG-MEZAHE-LAKOACH` = 1 (ת"ז); leading zeros normalised to 9 digits; check digit verified |
| `NetuneiMutzar/YeshutLakoach/SUG-MEZAHE-LAKOACH` | סוג מזהה לקוח | not stored | - | gate only: 2 passport, 3 corporation, 4 other -> product rejected (`unsupported_id_type`) |
| `.../YeshutLakoach/SHEM-PRATI` | שם פרטי | vault | `client_identity` first name | trimmed |
| `.../YeshutLakoach/SHEM-MISHPACHA` | שם משפחה | vault | `client_identity` last name | trimmed |
| `.../YeshutLakoach/MISPAR-CELLULARI`, else `MISPAR-TELEPHONE-KAVI` | טלפון סלולארי / קווי | vault | `client_identity` phone | mobile preferred |
| `.../YeshutLakoach/E-MAIL` | כתובת דוא"ל | vault | `client_identity` email | trimmed |
| `.../YeshutLakoach/SHEM-RECHOV`, `MISPAR-BAIT`, `MISPAR-DIRA`, `SHEM-YISHUV`, `MIKUD` | רחוב, מספר בית, דירה, יישוב, מיקוד | vault | `client_identity` address | joined into one string; the city goes nowhere else |
| `.../YeshutLakoach/TAARICH-LEYDA` | תאריך לידה | vault; analytics as age | `client_identity` date of birth; `client_profile.age` | YYYYMMDD -> date; age computed at import |
| `.../YeshutLakoach/MIN` | מין | analytics | `client_profile.gender` | 1 זכר, 2 נקבה, 3 (unknown) -> empty |
| `.../YeshutLakoach/MATZAV-MISHPACHTI` | מצב משפחתי | analytics | `client_profile.marital_status` | 1 רווק/ה, 2 נשוי/אה, 3 גרוש/ה, 4 אלמן/ה, 6 ידוע/ה בציבור; 0 and 5 -> empty |
| `.../YeshutLakoach/MISPAR-YELADIM` | מספר ילדים | analytics | `client_profile.num_children` | integer |
| `NetuneiMutzar/SUG-MUTZAR` (+ `HP/PENSIA-VATIKA-O-HADASHA`) | סוג מוצר | analytics | `policies.product_type` | 1 ביטוח מנהלים, 2 קרן פנסיה (קרן פנסיה ותיקה when ותיקה = 1), 3 קופת גמל, 4 קרן השתלמות, 5 פוליסת חיסכון, 6 ביטוח סיכון, 7 ביטוח חיים למשכנתא, 8 ביטוח סיכון קולקטיבי, 9 קופת גמל להשקעה, 10 חיסכון לכל ילד |
| `HP/MISPAR-POLISA-O-HESHBON` | מספר פוליסה / מספר חשבון | vault | `policy_identity` policy number | trimmed; empty -> `missing_policy_number` |
| `HP/STATUS-POLISA-O-CHESHBON` | סטטוס הפוליסה/חשבון | analytics | `policies.status` | 1 -> פעיל; 2, 3, 4, 6, 7, 8, 9 -> לא פעיל; 10 (not relevant) -> empty |
| `HP/TAARICH-HITZTARFUT-MUTZAR`, else `HP/TAARICH-HITZTARFUT-RISHON` | תאריך הצטרפות לחשבון או פוליסה / לראשונה | analytics | `policies.join_month`, `join_year` | YYYYMMDD -> date; only month and year are stored |
| `PT/BlockItrot/Yitrot/PerutYitrot/TOTAL-CHISACHON-MTZBR` | סה"כ חיסכון מצטבר | analytics | `policies.balance` | sum of all rows of all budget blocks |
| `PT/PirteiHafkadaAchrona/PerutPirteiHafkadaAchrona/TOTAL-HAFKADA` | סה"כ הפקדה אחרונה | analytics | `policies.monthly_deposit` | see "Monthly deposit" |
| `.../PerutPirteiHafkadaAchrona/SUG-HAFKADA`, `TAARICH-HAFKADA-ACHARON` | סוג הפקדה, חודש ייחוס אחרון | not stored | - | select the regular deposit (1) of the latest month |
| `PT/NetuneiGvia/TADIRUT-TASHLUM` | תדירות תשלום | not stored | - | 1 yearly /12, 2 half-yearly /6, 3 quarterly /3, 4 monthly, 5 one-off -> no monthly deposit |
| `PT/PirteiOved/STATUS-MAASIK` | סטטוס מעסיק | not stored | - | 2 / 3 (previous employers): that block's deposit is not counted |
| `PT/PerutHotzaot/MivneDmeiNihul/PerutMivneDmeiNihul/SHEUR-DMEI-NIHUL` where `SUG-HOTZAA` = 2 | שיעור דמי ניהול (מהפקדה) | analytics | `policies.deposit_fee_pct` | yearly rate as set for the client; highest row |
| same, where `SUG-HOTZAA` = 1 | שיעור דמי ניהול (מצבירה) | analytics | `policies.accumulation_fee_pct` | yearly rate as set for the client; highest row |
| `PT/PerutHotzaot/HotzaotBafoalLehodeshDivoach/SHEUR-DMEI-NIHUL-HAFKADA` | שעור דמי ניהול מהפקדה בפועל | analytics | `policies.deposit_fee_pct` | fallback when the structure block has no deposit row |
| `.../HotzaotBafoalLehodeshDivoach/SHEUR-DMEI-NIHUL-TZVIRA` | שעור דמי ניהול מצבירה בפועל (חודשי) | analytics | `policies.accumulation_fee_pct` | fallback only: monthly rate x 12 |
| `PT/PerutMasluleiHashkaa/SHEM-MASLUL-HASHKAA` (+ `SCHUM-TZVIRA-BAMASLUL`) | שם מסלול השקעה, סכום צבירה במסלול | analytics | `policies.investment_track` | the name of the track holding the most money |
| `HP/Kisuim/ZihuiKisui/PirteiKisuiBeMutzar/SUG-KISUY-BITOCHI` | סוג הכיסוי הביטוחי | analytics | `coverages.coverage_type` | 1 מוות, 2 נכות, 3 מוות מתאונה, 4 נכות מתאונה, 5 אובדן כושר עבודה, 6 שחרור מתשלום, 9 מוות ואובדן כושר עבודה, 10 אחר. **7 (מחלות קשות) is health: not imported. 8 (savings component) is not a cover.** Only the main insured (`SUG-MEVUTACH` 1 or 4) |
| `.../PirteiKisuiBeMutzar/SCHUM-BITUACH` (+ `SCHUM-SHEUR`) | סכום הביטוח | analytics | `coverages.amount` | used when > 0 and `SCHUM-SHEUR` is not 2 (rate) |
| `.../ZihuiKisui/SchumeiBituahYesodi/SCHUM-BITUAH-LEMAVET` | סכום ביטוח למקרה מוות | analytics | `coverages.amount` | for a death cover whose `SCHUM-BITUACH` is 0 (basic cover) |
| `.../ZihuiKisui/KisuiBKerenPensia/SACH-PENSIAT-NECHUT` | סך פנסיית נכות בש"ח | analytics | `coverages` type נכות | monthly pension; only when > 0 |
| `.../ZihuiKisui/KisuiBKerenPensia/KITZBAT-SHEERIM-LEALMAN-O-ALMANA` | קצבת שארים לאלמן/ת | analytics | `coverages` type שארים | monthly pension; only when > 0 |
| `HP/PerutMitryot/KOD-SUG-MUTZAR-BITUACH`, `SCHUM-BITUACH` (when `KAYAM-KISUY-BITUCHI-COLECTIVI-LEAMITIM` = 1) | הכיסוי הביטוחי הניתן (קולקטיבי), סכום הביטוח | analytics | `coverages` | 1 מוות, 2 נכות, 3 מוות מתאונה, 4 נכות מתאונה, 5 אובדן כושר עבודה, 7 אחר, 8 שחרור מתשלום. **6 (מחלות קשות): not imported** |
| `YeshutNimaansofi/MISPAR-ZIHUI-NIMAAN` when `KOD-NIMAAN` = 3 (מפיץ) and `SUG-MEZAHE-NIMAAN` = 12 (מספר בעל רישיון) | מספר זיהוי גורם נמען | agency user mapping | not stored in analytics | trimmed; applies to every policy of that product |

**Monthly deposit.** For each budget block (`PirteiTaktziv`) of a current
employer: the regular deposits (`SUG-HAFKADA` = 1) of the latest reference
month are added, then divided by the months one payment covers
(`TADIRUT-TASHLUM`). The blocks are added up and rounded to agorot. A policy
whose status is not פעיל gets no monthly deposit, because its "last deposit"
can be years old.

**Same client in several products or files.** One `ParsedClient` per ID number
per file; the first non-empty value of each field wins.

**Duplicates.** The same managing company + policy number twice in one file:
the last one is kept and the earlier one is recorded as `duplicate_policy`.

### Not imported

| Element / block | Meaning | Why |
|---|---|---|
| `PirteiKisuiBeMutzar/KOD-ISHUN`, `IND-CHITUM`, `TAARICH-CHITUM`, `HACHRAGA`, `SUG-HACHRAGA`, `KOLEL-SIUD`, `NACHUT-MITPATAHAT` | קוד מעשן, חיתום, החרגה, סיעוד | health / medical underwriting |
| `ZihuiKisui/PirteiTosafot/*` (`TOSEFET-TAARIF`, `KOD-SUG-TOSEFET`, `SHEUR-TOSEFET`, `PROMIL-TOSEFET`) | תוספת רפואית / מקצועית לתעריף | health / medical underwriting |
| `SUG-KISUY-BITOCHI` = 7, `KOD-SUG-MUTZAR-BITUACH` = 6 | כיסוי מחלות קשות | health cover: the whole cover is dropped |
| `HP/PirteyTvia/*` | תביעות (סוג תביעה, אחוז נכות, סטטוס) | health / claims |
| `ZihuiKisui/Miktsoa-Isuk-Tachviv/*` | תחביבים, עיסוק, מקצוע | free text, underwriting |
| every `HEAROT` | הערות | free text |
| `NetuneiMutzar/YeshutMaasik/*`, `PT/PirteiOved/MPR-MAASIK-BE-YATZRAN`, `PT/NetuneiGvia/SHEM-MESHALEM`, `MISPAR-ZIHUY-MESHALEM` | שם מעסיק, ח.פ. מעסיק, משלם | employer name / ID: not imported for now |
| `PT/PirteiHaasaka/*` (`SACHAR-POLISA` ...), `SACHAR-KOVEA-LE-NECHUT-VE-SHEERIM` | שכר | not in the target model |
| `YeshutLakoach/SHEM-MISHPACHA-KODEM`, `PTIRA`, `TAARICH-PTIRA`, `ERETZ`, `SEMEL-YESHUV`, `MISPAR-KNISA`, `TA-DOAR`, `MISPAR-FAX`, `MISPAR-SHLUCHA` | שם קודם, פטירה, פרטי כתובת נוספים | not in the target model |
| `HP/NetuneiAmitOmevutach/MISPAR-ZIHUY`, `ZihuiKisui/PirteiMevutach/*` | מספר זיהוי המבוטח | the policy is attached to the client in `YeshutLakoach`; a different insured person is not imported |
| `HP/NetuneiSheerim/*`, `ZihuiKisui/Mutav/*` | שארים, מוטבים (names, IDs, dates of birth) | other people's identities |
| `HP/PerutMeyupeKoach/*` | מיופה כח (agent / adviser ID and name) | a person's ID, not a licence number |
| `HP/MPR-MEFITZ-BE-YATZRAN` | מספר מפיץ אצל היצרן | company-internal number, not a licence number |
| `HP/Halvaa/*`, `HP/PerutShiabudIkul/*` | הלוואות, שעבוד, עיקול | not in the target model |
| `HP/SHEM-TOCHNIT`, `HP/KIDOD-ACHID`, `ZihuiKisui/SHEM-KISUI-YATZRAN` | שם התוכנית, קידוד אחיד, שם הכיסוי | not in the target model |
| `HP/YitraLefiGilPrisha/*`, `HP/Tsua/*`, `PT/PerutHafkadotMetchilatShana/*`, `PT/MeshichaNiud/*`, `PT/ChovotPigurim/*`, `PT/PerutYitrotLesofShanaKodemet/*`, `Yitrot/PerutYitraLeTkufa/*`, `Yitrot/YitrotShonot/*`, `Yitrot/NesilutTag/*`, `TOTAL-ERKEI-PIDION` | תחזיות, תשואות, הפקדות מתחילת שנה, משיכות, חובות, שכבות יתרה, ערכי פדיון | not in the target model |
| all dates except date of birth and join date (`TAARICH-NECHONUT`, `TAARICH-IDKUN-STATUS`, cover start / end ...) | תאריכים | exact dates are not kept |
| `KoteretKovetz/*`, `ReshumatSgira/*`, `IshKesherYeshutYatzran/*`, `YeshutMetafel/*` | כותרת קובץ, רשומת סגירה, אנשי קשר | file metadata, contact persons |

---

## Har HaBituach export (הר הביטוח), sheet "תיק ביטוחי"

Layout of the real export: title in B2 (merged B2:E2) with the date in F2,
headers in row 4, data from row 5. The parser finds the header row by its
column names, so the title row is optional. `.xlsx` and `.csv` (UTF-8 with or
without BOM, or Windows-1255; comma, semicolon or tab) are accepted.

| # | Column | Target | Column | Transform |
|---|---|---|---|---|
| 1 | תעודת זהות | vault | `client_identity` id number | text or number; padded to 9 digits; check digit verified |
| 2 | ענף ראשי | analytics (indirect) | `policies.product_type` (last fallback) | also the health test, see below |
| 3 | ענף (משני) | analytics (indirect) | `policies.product_type` (fallback), `coverages.coverage_type` | ריסק / מוות / משכנתא -> מוות; אובדן כושר -> אובדן כושר עבודה; נכות -> נכות; תאונות אישיות -> תאונות אישיות. No amounts in this export |
| 4 | סוג מוצר | analytics | `policies.product_type` | keyword map to a display string (ביטוח סיכון, ביטוח חיים למשכנתא, ביטוח מנהלים, ביטוח אובדן כושר עבודה, ביטוח תאונות אישיות, פוליסת חיסכון, ביטוח דירה, ביטוח רכב, ביטוח חיים ...). An unknown value is passed on only if it is a short Hebrew phrase without digits, otherwise "אחר" |
| 5 | חברה | vault + analytics | `policy_identity.managing_company`, `policies.managing_company` | trimmed, as given |
| 6 | תקופת ביטוח | analytics | `policies.join_month`, `join_year` | the first date in the cell (dd/mm/yyyy) is the start; the end date is not imported |
| 7 | פרטים נוספים | **not imported** | - | free text; the column is never read |
| 8 | פרמיה בש"ח | analytics | `policies.monthly_deposit` | see column 9 |
| 9 | סוג פרמיה | not stored | - | חודשית as is; שנתית / 12; חצי שנתית / 6; רבעונית / 3; rounded to agorot. חד פעמית or unknown -> no monthly deposit |
| 10 | מספר פוליסה | vault | `policy_identity` policy number | text or number, trimmed |
| 11 | סיווג תכנית | not imported | - | read only for the health test |

Not available in this export: names, phone, address, date of birth, status,
balance, fees, investment track, insured amounts, agent licence.

**Health rows.** A row whose ענף ראשי, ענף (משני), סוג מוצר or סיווג תכנית
contains one of: בריאות, רפוא, מחלות, סיעוד, ניתוח, תרופות, השתלות, שיניים,
אמבולטורי, אשפוז is rejected as `health_not_imported`. Nothing of the row is
kept: no policy, no premium, and no client record if that was the person's only row.

**Rows of one policy.** The export has a row per branch of a policy. Rows with
the same ID number + company + policy number become one policy: premiums are
added, the earliest start date is used, the product type comes from the first
row. Two rows of the same policy with the same branches and product type are
duplicates: the last one is kept, the earlier is rejected as `duplicate_policy`.

---

## Rejections

A rejection is `location` + `reason`. The location is an element path
(Mislaka) or a row number (Har HaBituach). No value from the file is ever part
of a rejection, including XSD error messages (only the line number is kept).

| Reason | Meaning |
|---|---|
| `schema_invalid` | Mislaka: not well-formed XML, or fails the XSD. Single rejection, no data |
| `unsafe_xml` | Mislaka: the file has a DOCTYPE (entity declarations). Single rejection, no data |
| `unsupported_format` | Har HaBituach: old `.xls`, broken `.xlsx`, binary data |
| `header_not_found` | Har HaBituach: no row with the expected column names |
| `missing_id` | no ID number |
| `invalid_id_check_digit` | the ID number fails the check digit |
| `unsupported_id_type` | Mislaka: passport, corporation or other identifier |
| `missing_policy_number` | no policy / account number |
| `missing_company` | no managing company name |
| `duplicate_policy` | an earlier copy of a policy that appears again (the last one is kept) |
| `health_not_imported` | Har HaBituach: health / medical row |
