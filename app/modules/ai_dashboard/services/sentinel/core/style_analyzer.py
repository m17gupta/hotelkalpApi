# core/style_analyzer.py
import base64
import json
from io import BytesIO
from openai import OpenAI
import os

class StyleAnalyzer:
    def __init__(self, model_name="gpt-4o"):
        self.client = OpenAI(api_key=os.getenv("OPENAI_API_KEY"))
        self.model_name = model_name

    def analyze_colors(self, image_buffer: BytesIO) -> dict:
        """
        Extracts hex codes and paint names using your specific JSON prompt.
        """
        # 1. Prepare Image
        image_base64 = base64.b64encode(image_buffer.read()).decode('utf-8')
        image_buffer.seek(0) # Reset buffer for future use

        # 2. Your Original System Prompt
        system_prompt = """
        You are an AI color picker assistant. Analyze the exterior colors of this house image and return ONLY a valid JSON object. 
        Do NOT include any explanation.
        Respond in this strict JSON format:
        {
          "siding": { "color_description": "", "hex_code": "", "closest_paint_matches": {"sherwin_williams": ""} },
          "roof": { "color_description": "", "hex_code": "", "closest_paint_matches": {"sherwin_williams": ""} },
          "window_trim": { "color_description": "", "hex_code": "", "closest_paint_matches": {"sherwin_williams": ""} },
          "front_door": { "color_description": "", "hex_code": "", "closest_paint_matches": {"sherwin_williams": ""} },
          "porch_columns": { "color_description": "", "hex_code": "", "closest_paint_matches": {"sherwin_williams": ""} },
          "accents": { "color_description": "", "hex_code": "", "closest_paint_matches": {"sherwin_williams": ""} }
        }
        """

        try:
            response = self.client.chat.completions.create(
                model=self.model_name,
                messages=[
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": [
                        {"type": "text", "text": "Extract the color palette."},
                        {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{image_base64}"}}
                    ]}
                ],
                response_format={"type": "json_object"},
                temperature=0
            )
            return json.loads(response.choices[0].message.content)
        except Exception as e:
            print(f"⚠️ Color Analysis Failed: {e}")
            return {}

    def get_style_transfer_instruction(self, raw_prompt: str, reference_colors: dict) -> str:
        """
        Maps user words (e.g. 'walls') to your technical palette keys (e.g. 'siding').
        """
        instruction = ""
        
        # Your mapping logic
        segment_map = {
            "wall": "siding", "siding": "siding", "brick": "siding", "stone": "siding",
            "trim": "window_trim", "window": "window_trim",
            "door": "front_door", "garage": "front_door",
            "roof": "roof",
            "column": "porch_columns", "pillars": "porch_columns"
        }

        # Check what the user mentioned
        text_lower = raw_prompt.lower()
        for user_term, tech_key in segment_map.items():
            if user_term in text_lower and tech_key in reference_colors:
                color_data = reference_colors[tech_key]
                color_name = color_data.get("color_description", "custom color")
                hex_code = color_data.get("hex_code", "")
                brand = color_data.get("closest_paint_matches", {}).get("sherwin_williams", "")
                
                # Build the instruction
                instruction += f"- Apply {color_name} ({hex_code}, SW {brand}) to the {user_term}.\n"
        
        return instruction
