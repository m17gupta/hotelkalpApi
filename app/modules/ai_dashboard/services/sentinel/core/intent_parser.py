from typing import Dict, Any, List

class IntentParser:
    def __init__(self):
        # --- 1. MASTER ONTOLOGY ---
        self.EXTERIOR_CLASSES = {
            "wall": ["siding", "cladding", "brick", "stone", "stucco", "paint", "vertical siding", "shake", "white", "black", "grey", "concrete"],
            "roof": ["shingles", "metal roof", "dormer", "chimney", "gable", "vent", "gutters", "fascia", "tiles", "roofing"],
            "windows": ["window", "shutters", "bay window", "awning", "window trim", "header", "glass", "pane"],
            "door": ["front door", "garage door", "entry", "side door", "door frame"],
            "structure": ["porch", "deck", "columns", "pillars", "railing", "ceiling", "trellis", "beams", "steps", "stairs", "balcony"],
            "landscape": ["driveway", "walkway", "grass", "plants", "fence", "gate", "mailbox", "trees", "bushes", "bush", "tree", "plant", "flower", "garden", "lawn", "hedge"],
            "lighting": ["exterior lighting", "lanterns", "sconces", "light", "lamp", "post light"],
            "vehicles": ["car", "truck", "suv", "van", "bicycle", "bike", "vehicle", "cars", "motorcycle"]
        }

        self.INTERIOR_CLASSES = {
            "wall": ["paint", "wallpaper", "paneling", "wainscoting", "plaster", "accent wall"],
            "floor": ["hardwood", "carpet", "tile", "rug", "laminate", "flooring", "concrete"],
            "ceiling": ["paint", "crown molding", "beams", "tray ceiling", "drywall"],
            "windows": ["window", "curtains", "blinds", "shades", "drapes", "window trim", "glass"],
            "door": ["door", "sliding door", "french door", "door frame", "closet door"],
            "furniture": ["sofa", "couch", "coffee table", "chair", "bed", "cabinet", "dining table", "armchair", "desk", "bookshelf", "dresser", "nightstand", "ottoman"],
            "decor": ["artwork", "mirror", "plant", "fireplace", "shelf", "vase", "television", "rug", "photo frame", "photoframe", "picture frame", "painting", "wall art", "frame", "picture"],
            "lighting": ["lamp", "chandelier", "sconce", "pendant", "track lighting", "ceiling light", "floor lamp"]
        }

    def parse(self, user_text: str, visual_context: str = "unknown", scene_inventory: List[str] = None) -> Dict[str, Any]:
        text_lower = user_text.lower()
        print(f"🧠 Parsing: '{user_text}' | Context: {visual_context}")

        # --- STEP 1: Determine Context ---
        if visual_context in ["exterior", "interior"]:
            intent_type = visual_context
        else:
            intent_type = "exterior" if any(w in text_lower for w in ["house", "exterior", "roof"]) else "interior"

        # --- STEP 2: Detect Targets (Text + Vision) ---
        ontology = self.EXTERIOR_CLASSES if intent_type == "exterior" else self.INTERIOR_CLASSES
        text_detected_targets = []
        
        # Find everything the user MENTIONED in text
        for category, items in ontology.items():
            if category in text_lower:
                if not any(item in text_lower for item in items): text_detected_targets.append(category)
            for item in items:
                if item in text_lower: text_detected_targets.append(item)

        # --- STEP 3: REALITY CHECK ---
        final_targets = []
        trust_triggers = ["add", "install", "place", "buy", "put", "new", "remove", "delete", "clear", "replace", "change"]
        should_trust_user = any(verb in text_lower for verb in trust_triggers)
        
        if scene_inventory and not should_trust_user:
            print(f"🕵️‍♂️ Reality Check Active. Inventory: {scene_inventory}")
            for target in text_detected_targets:
                target_lower = target.lower()
                is_valid = False
                
                # Check 1: Direct Match
                for existing_item in scene_inventory:
                    if target_lower in existing_item.lower() or existing_item.lower() in target_lower:
                        is_valid = True
                        break
                
                # Check 2: Category Match
                if not is_valid:
                    # Find category of target
                    target_cat = next((cat for cat, items in ontology.items() if target in items), None)
                    if target_cat:
                        # Check if any inventory item belongs to this category
                        for inv_item in scene_inventory:
                            if any(inv_item.lower() in i.lower() for i in ontology.get(target_cat, [])) or inv_item.lower() == target_cat:
                                is_valid = True
                                break

                if is_valid: final_targets.append(target)
                else: print(f"⚠️ Dropped target '{target}' (Not found in inventory)")
        else:
            final_targets = text_detected_targets

        final_targets = list(set(final_targets))
        if not final_targets: final_targets = ["unknown"]

        # --- STEP 4: Cleanup Redundant Words ---
        final_targets.sort(key=len, reverse=True)
        clean_targets = []
        for t in final_targets:
            if not any(t != kept and t in kept for kept in clean_targets):
                clean_targets.append(t)
        final_targets = clean_targets

        # --- STEP 5: Exclusion Logic ---
        preserve_list = []
        if scene_inventory:
            for item in scene_inventory:
                if not any(t.lower() in item.lower() or item.lower() in t.lower() for t in final_targets):
                    preserve_list.append(item)
            
            # Category Fallback
            for category in ontology.keys():
                if not any(t.lower() in category.lower() for t in final_targets):
                     preserve_list.append(category.capitalize())
        else:
            if "unknown" not in final_targets:
                for category, items in ontology.items():
                    if category not in final_targets:
                        preserve_list.append(category.capitalize())

        return {
            "intent_type": intent_type,
            "target_object": ", ".join(final_targets),
            "details": user_text,
            "preserve_constraints": list(set(preserve_list))
        }