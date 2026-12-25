# core/knowledge_base.py

# 1. The "Universe": Every single label your system/model can recognize.
ALL_LABELS = {
    # Wall Elements
    "Siding", "Vertical Siding", "Shake", "Shingle", "EIFS", "Stone", "Stucco", 
    "Brick", "Brick-A", "Brick-B", "Brick-C", 
    "Cladding", "Cladding 1", "Cladding 2", "Cladding 3", "Cladding 4", "Cladding 5", 
    "Cladding 6", "Cladding 7", "Cladding 8", "Cladding 9", "Cladding 10", 
    "Cladding 11", "Cladding 12", "Cladding 13", "Cladding 14", "Cladding 15",
    "Paint", "Stain",

    # Roof Elements
    "Roofing", "Roofing 2", "Metal Roof", "Gutters", "Fascia", "Soffit", 
    "Dormer", "Cupola", "Chimney", "Vent", "Vent 1", "Vent 2", 
    "Roof Accent", "Roof Accent 1", "Roof Accent 2", 
    "Gable Accent", "Gable Accent 1", "Gable Accent 2", "Gable Accent 3", "Pediment",

    # Windows
    "Windows", "Windows 1", "Windows 2", "Windows 3", "Windows 4", "Windows 5",
    "Bay Window", "Shutters", "Shutters 2", "Awning", "Awning 1", "Awning 2",

    # Doors
    "Door", "Door 1", "Door 2", "Door 3", "Front Door", "Garage Doors",

    # Trim & Details
    "Trim", "Trim 1", "Trim 2", "Trim 3", "Trim 4", "Trim 5", "Trim 6", 
    "Header", "Corbels",

    # Structure / Porch
    "Porch", "Covered Porch", "Deck", "Railing", "Railing 1", "Railing 2", 
    "Columns", "Columns 1", "Columns 2", "Pillars", 
    "Ceiling", "Beadboard", "Trellis", "Trellis 1", "Trellis 2",

    # Landscape
    "Landscape", "Driveway", "Pavement", "Walkway", "Patio", "Steps", 
    "Fence", "Gate", "Mailbox", "Address Number", 
    "Planter Box", "Planter Box 1", "Planter Box 2", "Planter Box 3",

    # Lighting
    "Lighting", "Lighting 1", "Lighting 2", "Lighting 3", "Lighting 4",

    # Misc
    "Custom", "Miscellaneous", "Other", "Other 1", "Other 2", "Other 3", "Other 4", "Other 5"
}

# 2. The Groupings: Mapping user concepts to specific labels
CATEGORY_MAP = {
    "wall": {
        "Siding", "Vertical Siding", "Shake", "Shingle", "EIFS", "Stone", "Stucco",
        "Brick", "Brick-A", "Brick-B", "Brick-C",
        "Cladding", "Cladding 1", "Cladding 2", "Cladding 3", "Cladding 4", "Cladding 5",
        "Cladding 6", "Cladding 7", "Cladding 8", "Cladding 9", "Cladding 10",
        "Cladding 11", "Cladding 12", "Cladding 13", "Cladding 14", "Cladding 15",
        "Paint", "Stain"
    },
    "roof": {
        "Roofing", "Roofing 2", "Metal Roof", "Gutters", "Fascia", "Soffit", 
        "Dormer", "Cupola", "Chimney", "Vent", "Vent 1", "Vent 2", 
        "Roof Accent", "Roof Accent 1", "Roof Accent 2", 
        "Gable Accent", "Gable Accent 1", "Gable Accent 2", "Gable Accent 3", "Pediment"
    },
    "window": {
        "Windows", "Windows 1", "Windows 2", "Windows 3", "Windows 4", "Windows 5",
        "Bay Window", "Shutters", "Shutters 2", "Awning", "Awning 1", "Awning 2"
    },
    "door": {
        "Door", "Door 1", "Door 2", "Door 3", "Front Door", "Garage Doors"
    },
    "landscape": {
        "Landscape", "Driveway", "Pavement", "Walkway", "Patio", "Steps", 
        "Fence", "Gate", "Mailbox", "Address Number", "Planter Box", 
        "Planter Box 1", "Planter Box 2", "Planter Box 3"
    },
    "trim": {
        "Trim", "Trim 1", "Trim 2", "Trim 3", "Trim 4", "Trim 5", "Trim 6", 
        "Header", "Corbels"
    }
}

# 3. Add Readable Names for the Prompt (This was missing)
CATEGORY_DISPLAY_NAMES = {
    "wall": "Wall Materials (Brick, Siding, Paint)",
    "roof": "Roofing and Chimneys",
    "window": "Windows and Shutters",
    "door": "Doors and Garage Doors",
    "landscape": "Landscaping, Driveway, and Plants",
    "trim": "Trim, Gutters, and Moldings"
}

def get_constraints_for_target(target_category: str) -> list[str]:
    """
    Returns the HUGE list of specific items (Use this for MASKING).
    """
    target_category = target_category.lower()
    if target_category not in CATEGORY_MAP:
        return [] # Protect nothing if unknown
    
    items_to_change = CATEGORY_MAP[target_category]
    items_to_preserve = ALL_LABELS - items_to_change
    return list(items_to_preserve)

def get_simplified_constraints(target_category: str) -> str:
    """
    Returns a short, readable string of categories to protect (Use this for PROMPTS).
    Example: "Do NOT modify: Wall Materials, Roof, Landscape"
    """
    target_category = target_category.lower()
    
    # Get all categories EXCEPT the target
    protected_keys = [key for key in CATEGORY_MAP.keys() if key != target_category]
    
    # Convert to readable names
    readable_list = [CATEGORY_DISPLAY_NAMES.get(k, k) for k in protected_keys]
    
    return ", ".join(readable_list)