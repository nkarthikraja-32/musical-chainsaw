#!/usr/bin/env python3
import requests, random, time, os, threading, json
from datetime import datetime
from flask import Flask, render_template_string, jsonify, request

# =============================== CONFIGURATION ===============================
# UPSTASH REDIS (Hive Mind for 'Tried' database)
UPSTASH_URL = "https://willing-mosquito-100436.upstash.io"  
UPSTASH_TOKEN = "gQAAAAAAAYhUAAIocDIzZjg2YmY4MTVhNDg0OGRjYmJmMzMzZDU0OGJkM2M3NnAyMTAwNDM2"              

# UPSTASH REDIS (For Saving 'Loot/Hits')
LOOT_UPSTASH_URL = "https://steady-sculpin-40512.upstash.io"
LOOT_UPSTASH_TOKEN = "AZ5AAAIgcDE4NzZjMGQ0YTc3ZDI0ZTMwOWFlNDkyNDdkM2MyYWEyYg"

AVAILABLE_DOMAINS = {
    "unity": "https://prodapi.unitycashbackoffer.com",
    "golden": "https://prodapi.goldensellacashbackoffer.com",
}

PORT = int(os.environ.get("PORT", 10000))
GLOBAL_DELAY = 2.6 

stats = {
    "session_tried": 0,    
    "db_total": 0,         
    "valid_found": 0,      
    "active_workers": 0,
    "logs": [],
    "loot": [],
}

# =============================== CLOUD & SHEETS VAULT ===============================
class Vault:
    def __init__(self):
        self.upstash_url = UPSTASH_URL.rstrip('/')
        self.upstash_headers = {
            "Authorization": f"Bearer {UPSTASH_TOKEN}",
            "Content-Type": "application/json"
        }

        self.loot_upstash_url = LOOT_UPSTASH_URL.rstrip('/')
        self.loot_headers = {
            "Authorization": f"Bearer {LOOT_UPSTASH_TOKEN}",
            "Content-Type": "application/json"
        }

        self.lock = threading.Lock()
        self.local_tried = set()
        self.pending_batch = set()

        self.update_db_total()
        self.load_upstash_loot()

    def update_db_total(self):
        """Asks Upstash exactly how many coupons are in the database"""
        try:
            payload = ["SCARD", "tried_coupons"]
            resp = requests.post(self.upstash_url, headers=self.upstash_headers, json=payload, timeout=10).json()
            if "result" in resp:
                stats["db_total"] = resp["result"]
        except Exception as e:
            print("Error fetching DB total:", e)

    def push_batch_to_upstash(self, batch):
        """Pushes a chunk of tried coupons to Redis in one swift move"""
        if not batch: return
        try:
            payload = ["SADD", "tried_coupons"] + batch
            requests.post(self.upstash_url, headers=self.upstash_headers, json=payload, timeout=15)
            self.update_db_total()
        except Exception as e:
            print("Error pushing to Upstash:", e)

    def load_upstash_loot(self):
        """Safely loads previous successful hits from Upstash Redis into the UI"""
        try:
            payload = ["LRANGE", "monarch_loot", "0", "-1"]
            resp = requests.post(self.loot_upstash_url, headers=self.loot_headers, json=payload, timeout=10).json()
            if "result" in resp and resp["result"]:
                # Redis LRANGE returns items in order
                stats["loot"] = [json.loads(item) for item in resp["result"]]
                stats["valid_found"] = len(stats["loot"])
        except Exception as e:
            print("Error loading loot from Upstash:", e)

    def _push_to_upstash_loot_thread(self, entry):
        """Background thread to push a hit to Upstash without lagging the hunter"""
        try:
            payload = ["LPUSH", "monarch_loot", json.dumps(entry)]
            requests.post(self.loot_upstash_url, headers=self.loot_headers, json=payload, timeout=10)
        except Exception as e:
            print("Failed to save hit to Upstash:", e)

    def save_hit(self, entry):
        """Saves a 200/Success to memory and sends to Upstash Loot DB"""
        with self.lock:
            stats["loot"].insert(0, entry)
            stats["valid_found"] = len(stats["loot"])
            
            # Fire and forget Upstash push
            threading.Thread(target=self._push_to_upstash_loot_thread, args=(entry,), daemon=True).start()

    def is_new(self, coupon):
        with self.lock:
            if coupon in self.local_tried:
                return False
            
            self.local_tried.add(coupon)
            self.pending_batch.add(coupon)

            if len(self.pending_batch) >= 50:
                batch = list(self.pending_batch)
                self.pending_batch.clear()
                threading.Thread(target=self.push_batch_to_upstash, args=(batch,)).start()
                
            return True

vault = Vault()

# =============================== HUNTER ENGINE ===============================
def hunter_worker(auth_token, target_url):
    global stats
    stats["active_workers"] += 1
    session = requests.Session()
    alpha, nums = "ABCDEFGHIJKLMNOPQRSTUVWXYZ", "0123456789"

    while True:
        coupon = f"{random.choice(alpha)}{random.choice(alpha)}{random.choice(nums)}{random.choice(alpha)}{random.choice(alpha)}{random.choice(alpha)}{random.choice(nums)}"

        if not vault.is_new(coupon):
            continue

        stats["session_tried"] += 1

        try:
            time.sleep(GLOBAL_DELAY)

            fake_ip = f"{random.randint(1, 254)}.{random.randint(1, 254)}.{random.randint(1, 254)}.{random.randint(1, 254)}"
            headers = {
                "Authorization": f"Bearer {auth_token}",
                "Content-Type": "application/json",
                "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)",
                "X-Forwarded-For": fake_ip,
                "X-Real-IP": fake_ip,
            }

            resp = session.post(
                f"{target_url}/api/v1/redemption/coupon",
                headers=headers,
                json={"couponNo": coupon, "payoutType": "voucher"},
                timeout=12,
            )

            # --- SMART 429 HANDLING ---
            if resp.status_code == 429:
                retry_after = resp.headers.get("Retry-After") or resp.headers.get("x-ratelimit-reset")
                try:
                    wait_time = int(retry_after) if retry_after else 60
                except:
                    wait_time = 60
                
                stats["logs"].insert(0, f"<span style='color:orange'>[429] WAITING: {wait_time}s</span>")
                time.sleep(wait_time)
                continue

            # --- HIT HANDLING (200) ---
            if resp.status_code == 200:
                data = resp.json()
                msg = data.get("message", "").lower()

                if data.get("status") is True or "already redeemed" in msg:
                    entry = {
                        "time": datetime.now().strftime("%H:%M:%S"),
                        "code": coupon,
                        "domain": "UNITY" if "unity" in target_url else "GOLDEN",
                        "sniped": "already redeemed" in msg,
                        "details": data,
                    }
                    vault.save_hit(entry)
                    stats["logs"].insert(0, f"<span style='color:#0f0'>[HIT] {coupon} FOUND (SAVED TO UPSTASH LOOT)</span>")

            color = "#0f0" if resp.status_code == 200 else "#f44"
            stats["logs"].insert(0, f"<span style='color:{color}'>[{resp.status_code}] {coupon}</span>")
            if len(stats["logs"]) > 12: stats["logs"].pop()

            if resp.status_code == 401:
                stats["active_workers"] -= 1
                stats["logs"].insert(0, f"<span style='color:#f00'>[401] TOKEN DEAD. Worker Stopped.</span>")
                return

        except Exception:
            pass

# =============================== FLASK INTERFACE ===============================
app = Flask(__name__)

@app.route("/api/stats")
def get_stats(): return jsonify(stats)

@app.route("/api/sync")
def manual_sync():
    vault.update_db_total()
    return jsonify({"status": "Synced"})

@app.route("/api/start", methods=["POST"])
def start_hunt():
    data = request.json
    
    if not data.get("token") or len(data["token"].strip()) == 0:
        return jsonify({"status": "error", "message": "No Token Provided"}), 400

    threading.Thread(target=hunter_worker, args=(data["token"].strip(), AVAILABLE_DOMAINS[data["domain"]]), daemon=True).start()
    return jsonify({"status": "running"})

@app.route("/")
def index():
    return render_template_string("""
    <!DOCTYPE html>
    <body style="background:#000;color:#fff;font-family:monospace;padding:20px;">
        <h1 style="color:#00f3ff;margin:0;">MONARCH V7.5 <span style="font-size:12px;color:#555;">UPSTASH (TRIED) + UPSTASH (LOOT)</span></h1>
        
        <div style="border:1px solid #333;padding:15px;background:#0a0a0a;margin-top:10px;display:flex;justify-content:space-between;">
            <span>Session Tried: <b id="st" style="color:#fff;">0</b></span>
            <span>DB Total (Redis): <b id="dt" style="color:#ffaa00;">0</b></span>
            <span>Saved Hits: <b id="h" style="color:#0f0;">0</b></span>
            <span>Shadows: <b id="w" style="color:#aaa;">0</b></span>
        </div>
        <br>
        
        <div style="background:#111;padding:10px;border:1px solid #222;">
            <input type="text" id="t" placeholder="Auth Token" style="width:300px;background:#000;color:#fff;border:1px solid #444;padding:8px;">
            <select id="d" style="background:#000;color:#fff;border:1px solid #444;padding:8px;">
                <option value="unity">UNITY</option><option value="golden">GOLDEN</option>
            </select>
            <button onclick="start()" style="background:#00f3ff;color:#000;border:none;padding:9px 20px;font-weight:bold;cursor:pointer;">ARISE</button>
            <button onclick="sync()" style="background:#222;color:#fff;border:1px solid #444;padding:8px;cursor:pointer;">SYNC UI</button>
        </div>

        <div style="display:grid;grid-template-columns: 1fr 1.5fr; gap:20px; margin-top:20px;">
            <div>
                <h3>LIVE</h3>
                <div id="l" style="height:400px;overflow:auto;border:1px solid #222;padding:10px;font-size:12px;background:#050505;"></div>
            </div>
            <div>
                <h3 style="color:#0f0;">LOOT (SAVED IN UPSTASH)</h3>
                <div id="loot" style="height:400px;overflow:auto;border:1px solid #0f03;padding:10px;font-size:11px;color:#0ff;"></div>
            </div>
        </div>

        <script>
            function start(){ 
                const token = document.getElementById('t').value;
                if(!token) { alert('Please enter an Auth Token first!'); return; }
                fetch('/api/start',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({token:token,domain:document.getElementById('d').value})}); 
            }
            function sync(){ fetch('/api/sync'); }
            
            setInterval(()=>{
                fetch('/api/stats').then(r=>r.json()).then(d=>{
                    document.getElementById('st').innerText=d.session_tried;
                    document.getElementById('dt').innerText=d.db_total;
                    document.getElementById('h').innerText=d.valid_found;
                    document.getElementById('w').innerText=d.active_workers;
                    document.getElementById('l').innerHTML=d.logs.join('<br>');
                    document.getElementById('loot').innerHTML=d.loot.map(i=>`
                        <div style="border-bottom:1px solid #222;padding:5px;margin-bottom:5px;">
                            <b>[${i.time}] ${i.code}</b> (${i.domain})<br>
                            <span style="color:#555;">${JSON.stringify(i.details)}</span>
                        </div>
                    `).join('');
                })
            },2500);
        </script>
    </body>
    """)

if __name__ == "__main__":
    app.run(host="0.0.0.0", port=PORT)
