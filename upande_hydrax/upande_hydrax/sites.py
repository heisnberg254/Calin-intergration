"""One name per site for reports.

Calin's site and tariff fields hold several spellings of the same site (VV,
Valley View, ValleyView, Vallley View; Yamin, Yamin on the park), so reports
group by the name returned here."""

VALLEY_VIEW = "Valley View"
YAMIN = "Yamin"
MAVOKO = "Mavoko"
SITES = [VALLEY_VIEW, YAMIN, MAVOKO]
UNASSIGNED = "Unassigned"


def site_group(site=None, tariff=None):
    """The site a meter, house or token belongs to, from its tariff first (the
    tariff is what Calin bills by) and its site field otherwise."""
    for raw in (tariff, site):
        key = (raw or "").lower().replace(" ", "")
        if not key:
            continue
        if key.startswith("vv") or key.startswith("valleyview") or key.startswith("vallleyview"):
            return VALLEY_VIEW
        if key.startswith("yamin"):
            return YAMIN
        if key.startswith("mavoko"):
            return MAVOKO
    return UNASSIGNED
