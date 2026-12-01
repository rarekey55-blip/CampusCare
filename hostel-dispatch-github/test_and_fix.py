import json, urllib.error, urllib.request

import os
KEY = os.environ.get("GEMINI_API_KEY", "")
models_url = f"https://generativelanguage.googleapis.com/v1beta/models?key={KEY}"
data = json.loads(urllib.request.urlopen(models_url, timeout=12).read().decode())
flash_models = [
    m["name"].replace("models/", "")
    for m in data.get("models", [])
    if "generateContent" in m.get("supportedGenerationMethods", []) and "flash" in m["name"]
]
print("Available Flash models:", flash_models)

payload = json.dumps({"contents": [{"role": "user", "parts": [{"text": "Reply OK"}]}]}).encode()
for model in (["gemini-3.8-flash"] + flash_models):
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={KEY}"
    req = urllib.request.Request(url, data=payload, headers={"Content-Type": "application/json"}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=12) as resp:
            print(f"✓ WORKING MODEL: {model} (HTTP {resp.status})")
            break
    except urllib.error.HTTPError as e:
        print(f"✗ {model}: HTTP {e.code}")
