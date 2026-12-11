"""One name per site for reports.

Calin's site and tariff fields hold several spellings of the same site (VV,
Valley View, ValleyView, Vallley View; Yamin, Yamin on the park), so reports
group by the name returned here."""

VALLEY_VIEW = "Valley View"
YAMIN = "Yamin"
MAVOKO = "Mavoko"
PARADISE_PARK = "Paradise Park"
SITES = [VALLEY_VIEW, YAMIN, MAVOKO, PARADISE_PARK]
UNASSIGNED = "Unassigned"


_PREFIXES = (
    (VALLEY_VIEW, ("vv", "valleyview", "vallleyview")),
    (YAMIN, ("yamin",)),
    (MAVOKO, ("mavoko",)),
    # Its Calin tariff is spelled Parandise1
    (PARADISE_PARK, ("paradise", "parandise")),
)


def site_sql(*columns):
    """SQL expression giving the same site as site_group() for a row, checking the
    columns in order (pass the tariff column first). For queries that take
    parameters, as the LIKE patterns are written with %%."""
    whens = []
    for col in columns:
        key = f"LOWER(REPLACE(IFNULL({col}, ''), ' ', ''))"
        for name, prefixes in _PREFIXES:
            cond = " OR ".join(f"{key} LIKE '{p}%%'" for p in prefixes)
            whens.append(f"WHEN {cond} THEN '{name}'")
    return f"(CASE {' '.join(whens)} ELSE '{UNASSIGNED}' END)"


def site_group(site=None, tariff=None):
    """The site a meter, house or token belongs to, from its tariff first (the
    tariff is what Calin bills by) and its site field otherwise."""
    for raw in (tariff, site):
        key = (raw or "").lower().replace(" ", "")
        if not key:
            continue
        for name, prefixes in _PREFIXES:
            if key.startswith(prefixes):
                return name
    return UNASSIGNED
