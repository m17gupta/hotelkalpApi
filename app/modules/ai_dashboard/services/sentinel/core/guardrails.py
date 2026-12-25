from typing import List

class GuardrailInjector:
    def __init__(self):
        self.base_negative = "low quality, distorted, watermark, text, blurry"

    def apply_negative_constraints(self, preserve_list: List[str]) -> str:
        if not preserve_list:
            return self.base_negative

        clean_list = list(set([item.capitalize() for item in preserve_list if item]))
        constraints_str = ", ".join(clean_list)
        
        safety_layer = f"CRITICAL REQUIREMENT: Do NOT modify pixels corresponding to: {constraints_str}."
        
        return f"{self.base_negative}, {safety_layer}"