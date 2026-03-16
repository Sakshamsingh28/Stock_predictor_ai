import os
import json
import uuid
import base64
import io
import re
import datetime
from flask import Flask, render_template, request, jsonify
from flask_cors import CORS
from google import genai
from google.genai import types
from PIL import Image, ImageDraw, ImageFont

app = Flask(__name__)
CORS(app)

# --- CONFIGURATION ---
# PASTE YOUR KEY HERE
GOOGLE_API_KEY = "AIzaSyBwbeIv0wM1uXxbzl2o0QYOSQRlOsbowNI"
client = genai.Client(api_key=GOOGLE_API_KEY)

# --- DATA STORAGE ---
DATA_DIR = "training_data"
IMG_DIR = os.path.join(DATA_DIR, "images")
LOG_FILE = os.path.join(DATA_DIR, "feedback_log.json")

os.makedirs(IMG_DIR, exist_ok=True)
if not os.path.exists(LOG_FILE):
    with open(LOG_FILE, 'w') as f:
        json.dump([], f)

# --- MATH ENGINE (CALIBRATED) ---
def clean_price(price_str):
    if isinstance(price_str, (int, float)): return float(price_str)
    if not price_str: return 0.0
    clean = re.sub(r'[^\d.]', '', str(price_str))
    if clean.count('.') > 1:
        clean = clean.replace('.', '', clean.count('.') - 1)
    try: return float(clean)
    except: return 0.0

def price_to_y(price, max_price, min_price, height):
    try:
        if price <= 0 or max_price <= 0 or min_price <= 0: return -1
        if max_price <= min_price: return height // 2 
        
        # --- CALIBRATION V2 ---
        # TradingView Header (Top) ~5%
        # TradingView Date Axis (Bottom) ~8%
        chart_top_y = height * 0.05      
        chart_bottom_y = height * 0.92   
        
        price_range = max_price - min_price
        price_factor = (max_price - price) / price_range
        pixel_range = chart_bottom_y - chart_top_y
        y_pos = chart_top_y + (price_factor * pixel_range)
        
        return int(y_pos)
    except: return height // 2

# --- DRAWING ENGINE ---
def draw_trade_lines(image, ai_data):
    draw = ImageDraw.Draw(image, "RGBA")
    width, height = image.size
    
    max_p = clean_price(ai_data.get("chart_max_price"))
    min_p = clean_price(ai_data.get("chart_min_price"))
    entry_p = clean_price(ai_data.get("entry"))
    tp_p = clean_price(ai_data.get("take_profit"))
    sl_p = clean_price(ai_data.get("stop_loss"))
    
    entry_y = price_to_y(entry_p, max_p, min_p, height)
    tp_y = price_to_y(tp_p, max_p, min_p, height)
    sl_y = price_to_y(sl_p, max_p, min_p, height)

    signal = ai_data.get("signal", "NEUTRAL").upper()
    
    # Fallback Logic
    if entry_y == -1 or max_p == 0:
        entry_y = int(height * 0.5)
        is_bull = "BULLISH" in signal
        tp_y = int(height * 0.35) if is_bull else int(height * 0.65)
        sl_y = int(height * 0.65) if is_bull else int(height * 0.35)

    col_entry = (0, 200, 255, 255) 
    col_tp = (0, 255, 136, 255)    
    col_sl = (255, 50, 50, 255)    

    try: font = ImageFont.truetype("arialbd.ttf", 20)
    except: font = ImageFont.load_default()
    try: small_font = ImageFont.truetype("arial.ttf", 16)
    except: small_font = font

    # ONLY DRAW LINES IF NOT WAITING
    if "NEUTRAL" not in signal and "WAIT" not in signal:
        draw.line([(0, tp_y), (width, tp_y)], fill=col_tp, width=2)
        draw.text((width - 220, tp_y - 25), f"TP: {ai_data.get('take_profit')}", fill=col_tp, font=font)
        
        draw.line([(0, entry_y), (width, entry_y)], fill=col_entry, width=2)
        draw.text((width - 220, entry_y - 25), f"ENTRY: {ai_data.get('entry')}", fill=col_entry, font=font)
        
        draw.line([(0, sl_y), (width, sl_y)], fill=col_sl, width=2)
        draw.text((width - 220, sl_y - 25), f"SL: {ai_data.get('stop_loss')}", fill=col_sl, font=font)

    # BADGE
    badge_col = col_tp if "BULLISH" in signal else (col_sl if "BEARISH" in signal else (200, 200, 200))
    if "WAIT" in signal or "NEUTRAL" in signal: badge_col = (255, 180, 0, 255)

    draw.rectangle([(20, 20), (350, 140)], fill=(10, 10, 20, 230), outline=badge_col, width=1)
    draw.text((35, 30), f"SIGNAL: {signal}", fill=badge_col, font=font)
    draw.text((35, 60), f"CONFIDENCE: {ai_data.get('confidence', 'M').upper()}", fill=(255,255,255), font=small_font)
    draw.text((35, 85), f"TRAP: {ai_data.get('trap_check', 'Scanning')}", fill=(255, 200, 0), font=small_font)
    draw.text((35, 110), f"R:R: {ai_data.get('rr_ratio', 'N/A')}", fill=(200,200,200), font=small_font)

    return image

# --- AI BRAIN ---
def analyze_with_gemini(base64_image):
    try:
        if "," in base64_image: header, encoded = base64_image.split(",", 1)
        else: encoded = base64_image
        
        image_bytes = base64.b64decode(encoded)
        pil_image = Image.open(io.BytesIO(image_bytes)).convert("RGB")

        prompt = """
        You are an Objective Institutional Algorithm.
        
        STEP 1: Y-AXIS BOUNDS (CRITICAL)
        - "chart_max_price": Highest visible price on the Y-Axis.
        - "chart_min_price": Lowest visible price on the Y-Axis.
        
        STEP 2: ANALYSIS
        - Trend Up? Bull Flag or Bull Trap?
        - Trend Down? Bear Flag or Bear Trap?
        - Choppy / Middle of range? -> SIGNAL: WAIT.

        STEP 3: EXECUTE
        - Signal: BULLISH / BEARISH / WAIT.
        
        Output strictly JSON:
        {
            "chart_max_price": "Numeric string",
            "chart_min_price": "Numeric string",
            "signal": "BULLISH / BEARISH / WAIT",
            "confidence": "HIGH / MEDIUM / LOW",
            "entry": "Numeric string",
            "stop_loss": "Numeric string",
            "take_profit": "Numeric string",
            "trap_check": "Short string",
            "rr_ratio": "1:2",
            "reasoning": "Brief explanation",
            "smc_analysis": "Flow details"
        }
        """

        response = client.models.generate_content(
            model='gemini-flash-latest',
            contents=[types.Part.from_bytes(data=image_bytes, mime_type="image/png"), prompt]
        )
        
        if response.text:
            cleaned = response.text.replace('```json', '').replace('```', '').strip()
            result_json = json.loads(cleaned)
            annotated = draw_trade_lines(pil_image, result_json)
            
            buf = io.BytesIO()
            annotated.save(buf, format="PNG")
            new_b64 = "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode()
            return result_json, new_b64
            
        return None, None
    except Exception as e:
        print(f"Error: {e}")
        return None, None

# --- ROUTES ---
@app.route('/')
def home(): return render_template('index.html')

@app.route('/analyze', methods=['POST'])
def analyze():
    data = request.json
    res_data, img = analyze_with_gemini(data.get('image'))
    if res_data:
        # Normalize Signal for Frontend
        sig = res_data.get('signal', 'NEUTRAL').upper()
        if 'WAIT' in sig: sig = 'WAIT'
        
        return jsonify({
            "analyzed_image": img,
            "raw_result": res_data,
            "section_1_reasoning": { "text": res_data.get('reasoning'), "signal": sig },
            "section_2_trade": { "entry": res_data.get('entry'), "sl": res_data.get('stop_loss'), "tp": res_data.get('take_profit'), "rr_ratio": res_data.get('rr_ratio') },
            "section_3_smc": { "liquidity": res_data.get('trap_check'), "smart_money": res_data.get('smc_analysis') }
        })
    return jsonify({"error": "Failed"}), 500

@app.route('/feedback', methods=['POST'])
def feedback():
    try:
        data = request.json
        rating = data.get('rating')
        reason = data.get('reason', '')
        analysis = data.get('analysis')
        image_b64 = data.get('image')
        
        img_id = str(uuid.uuid4())[:8]
        img_filename = f"{img_id}_{rating}.png"
        img_path = os.path.join(IMG_DIR, img_filename)
        
        if "," in image_b64: header, encoded = image_b64.split(",", 1)
        else: encoded = image_b64
        
        with open(img_path, "wb") as fh:
            fh.write(base64.b64decode(encoded))
            
        log_entry = {
            "id": img_id,
            "timestamp": str(datetime.datetime.now()),
            "rating": rating,
            "error_reason": reason,
            "signal": analysis.get('signal'),
            "reasoning": analysis.get('reasoning'),
            "image_path": img_path
        }
        
        with open(LOG_FILE, 'r+') as f:
            logs = json.load(f)
            logs.append(log_entry)
            f.seek(0)
            json.dump(logs, f, indent=4)
            
        return jsonify({"status": "success"})
    except Exception as e:
        print(f"Feedback Error: {e}")
        return jsonify({"error": str(e)}), 500

if __name__ == '__main__':
    app.run(debug=True, port=5000)