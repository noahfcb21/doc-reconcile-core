"""CSI MasterFormat (Divisions 00-49) trade code catalog and normalizer."""

import re

from pydantic import BaseModel

CSI_DIVISIONS: dict[str, str] = {
    "00": "Procurement and Contracting Requirements",
    "01": "General Requirements",
    "02": "Existing Conditions",
    "03": "Concrete",
    "04": "Masonry",
    "05": "Metals",
    "06": "Wood, Plastics, and Composites",
    "07": "Thermal and Moisture Protection",
    "08": "Openings",
    "09": "Finishes",
    "10": "Specialties",
    "11": "Equipment",
    "12": "Furnishings",
    "13": "Special Construction",
    "14": "Conveying Equipment",
    "21": "Fire Suppression",
    "22": "Plumbing",
    "23": "Heating, Ventilating, and Air Conditioning (HVAC)",
    "25": "Integrated Automation",
    "26": "Electrical",
    "27": "Communications",
    "28": "Electronic Safety and Security",
    "31": "Earthwork",
    "32": "Exterior Improvements",
    "33": "Utilities",
    "34": "Transportation",
    "35": "Waterway and Marine Construction",
    "40": "Process Interconnections",
    "41": "Material Processing and Handling Equipment",
    "42": "Process Heating, Cooling, and Drying Equipment",
    "43": "Process Gas and Liquid Handling, Purification, and Storage Equipment",
    "44": "Pollution and Waste Control Equipment",
    "45": "Industry-Specific Manufacturing Equipment",
    "46": "Water and Wastewater Equipment",
    "48": "Electrical Power Generation",
}

CSI_SUBTRADES: dict[str, str] = {
    "03 30": "Cast-in-Place Concrete",
    "04 20": "Unit Masonry",
    "04 43": "Stone Masonry",
    "05 12": "Structural Steel Framing",
    "05 50": "Metal Fabrications",
    "06 40": "Architectural Woodwork & Millwork",
    "07 10": "Dampproofing and Waterproofing",
    "07 21": "Thermal Insulation",
    "07 50": "Membrane Roofing",
    "07 84": "Firestopping",
    "07 92": "Joint Sealants",
    "08 11": "Metal Doors and Frames",
    "08 14": "Wood Doors",
    "08 41": "Entrances and Storefronts",
    "08 44": "Curtain Wall and Glazed Assemblies",
    "08 71": "Door Hardware",
    "08 80": "Glazing",
    "09 21": "Plaster and Gypsum Board Assemblies",
    "09 29": "Gypsum Board",
    "09 30": "Tiling",
    "09 51": "Acoustical Ceilings",
    "09 63": "Masonry & Natural Stone Flooring (Marble/Granite/Slate)",
    "09 64": "Wood Flooring",
    "09 65": "Resilient Flooring",
    "09 66": "Terrazzo Flooring",
    "09 68": "Carpeting",
    "09 72": "Wall Coverings",
    "09 91": "Painting and Coatings",
    "10 21": "Compartments and Cubicles",
    "10 28": "Toilet, Bath, and Laundry Accessories",
    "12 36": "Countertops (Stone/Quartz/Solid Surface)",
    "14 21": "Electric Traction Elevators",
    "21 13": "Fire-Suppression Sprinkler Systems",
    "22 05": "Common Work Results for Plumbing",
    "22 11": "Facility Water Distribution",
    "22 40": "Plumbing Fixtures",
    "23 05": "Common Work Results for HVAC",
    "23 31": "HVAC Ducts and Casings",
    "23 33": "Air Duct Accessories (Dampers/Louvers)",
    "23 34": "HVAC Fans",
    "23 37": "Air Outlets and Inlets (Diffusers/Grilles)",
    "23 73": "Indoor Central-Station Air-Handling Units",
    "23 74": "Packaged Outdoor HVAC Equipment",
    "23 81": "Decentralized Unitary HVAC Equipment",
    "26 05": "Common Work Results for Electrical",
    "26 24": "Switchboards and Panelboards",
    "26 27": "Low-Voltage Distribution Equipment",
    "26 51": "Interior Lighting",
    "26 56": "Exterior Lighting",
    "27 15": "Communications Horizontal Cabling",
    "28 31": "Fire Detection and Alarm",
    "32 14": "Unit Paving",
}

_CSI_6DIGIT_RE = re.compile(
    r"\b(\d{2})[\s.\-]?(\d{2})[\s.\-]?(\d{2})(?:[\s.\-]?(\d{2}))?\b"
)
_CSI_DIV_RE = re.compile(r"\b(?:div(?:ision)?|sec(?:tion)?)\.?\s*0?(\d{1,2})\b", re.IGNORECASE)


class CSITradeInfo(BaseModel):
    division_code: str | None = None
    division_title: str | None = None
    section_code: str | None = None
    subtrade_title: str | None = None
    display_label: str


def resolve_csi_trade(
    spec_section: str | None = None,
    trade_hint: str | None = None,
) -> CSITradeInfo:
    """Resolve a CSI MasterFormat section or division into a normalized trade label."""
    candidates = [s.strip() for s in (spec_section, trade_hint) if s and s.strip()]
    for text in candidates:
        if m := _CSI_6DIGIT_RE.search(text):
            div = m.group(1)
            if div in CSI_DIVISIONS:
                sec = f"{div} {m.group(2)} {m.group(3)}"
                if m.group(4):
                    sec = f"{sec}.{m.group(4)}"
                lvl2 = f"{div} {m.group(2)}"
                div_title = CSI_DIVISIONS[div]
                sub_title = CSI_SUBTRADES.get(lvl2)
                label = f"Div {div} ({sub_title or div_title})"
                return CSITradeInfo(
                    division_code=div,
                    division_title=div_title,
                    section_code=sec,
                    subtrade_title=sub_title,
                    display_label=label,
                )

    for text in candidates:
        if m := _CSI_DIV_RE.search(text):
            div = m.group(1).zfill(2)
            if div in CSI_DIVISIONS:
                div_title = CSI_DIVISIONS[div]
                return CSITradeInfo(
                    division_code=div,
                    division_title=div_title,
                    display_label=f"Div {div} ({div_title})",
                )

    fallback = (trade_hint or spec_section or "").strip()
    return CSITradeInfo(
        display_label=fallback or "General / Unspecified Trade",
    )
