import json, os, re, shutil, subprocess, time, urllib.request

api_key = os.environ.get("GEMINI_API_KEY", "")
if not api_key and os.path.exists(".env"):
    for line in open(".env", encoding="utf-8"):
        if "GEMINI_API_KEY" in line and "=" in line:
            api_key = line.split("=", 1)[1].strip().strip("\"'")
            break
if not api_key:
    for fn in os.listdir("."):
        if fn.endswith(".py") and fn != "deploy_live.py":
            m = re.search(r"AIza[0-9A-Za-z_-]{35}", open(fn, encoding="utf-8", errors="ignore").read())
            if m:
                api_key = m.group(0)
                break

env = os.environ.copy()
if api_key:
    env["GEMINI_API_KEY"] = api_key
    print("✓ Loaded GEMINI_API_KEY", flush=True)

cf_bin = shutil.which("cloudflared") or os.path.expanduser("~/.local/bin/cloudflared")
if not os.path.exists(cf_bin):
    print("Downloading cloudflared...", flush=True)
    os.makedirs(os.path.dirname(cf_bin), exist_ok=True)
    urllib.request.urlretrieve("https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-linux-amd64", cf_bin)
    os.chmod(cf_bin, 0o755)

subprocess.run(["pkill", "-f", "uvicorn app:app"], stderr=subprocess.DEVNULL)
subprocess.run(["pkill", "-f", "cloudflared tunnel"], stderr=subprocess.DEVNULL)
subprocess.Popen(["uvicorn", "app:app", "--host", "127.0.0.1", "--port", "8000"], env=env)
time.sleep(2)

cf_log = open("cloudflared.log", "w")
subprocess.Popen([cf_bin, "tunnel", "--url", "http://127.0.0.1:8000"], stdout=cf_log, stderr=subprocess.STDOUT)

tunnel_url = None
for _ in range(30):
    time.sleep(1)
    m = re.search(r"https://[a-z0-9-]+\.trycloudflare\.com", open("cloudflared.log").read())
    if m:
        tunnel_url = m.group(0)
        break

if not tunnel_url:
    raise RuntimeError("Tunnel failed; check cloudflared.log")
print(f"✓ Live Backend Tunnel: {tunnel_url}", flush=True)

if os.path.exists("netlify_dist"):
    shutil.rmtree("netlify_dist")

# Auto-detect frontend directory or root HTML/JS/CSS files
frontend_dir = next((d for d in ("static", "frontend", "public", "templates", "web") if os.path.isdir(d) and os.path.exists(os.path.join(d, "index.html"))), None)
if frontend_dir:
    shutil.copytree(frontend_dir, "netlify_dist")
    print(f"✓ Packaged frontend from ./{frontend_dir}/", flush=True)
else:
    os.makedirs("netlify_dist", exist_ok=True)
    copied = []
    for fn in os.listdir("."):
        if fn.endswith((".html", ".js", ".css", ".svg")) and not fn.startswith("message_flow") and not fn.startswith("workflow_video"):
            shutil.copy2(fn, os.path.join("netlify_dist", fn))
            copied.append(fn)
    if not os.path.exists("netlify_dist/index.html"):
        raise RuntimeError(f"Could not find index.html anywhere in {os.getcwd()} (files: {os.listdir('.')})")
    print(f"✓ Packaged frontend files from root: {', '.join(copied)}", flush=True)

for root, _, files in os.walk("netlify_dist"):
    for fn in files:
        if fn.endswith((".html", ".js")):
            fp = os.path.join(root, fn)
            txt = open(fp, encoding="utf-8").read()
            for q in ('"', "'", "`"):
                txt = txt.replace(f"{q}/api/", f"{q}{tunnel_url}/api/")
                txt = txt.replace(f"{q}http://127.0.0.1:8000/api/", f"{q}{tunnel_url}/api/")
                txt = txt.replace(f"{q}http://localhost:8000/api/", f"{q}{tunnel_url}/api/")
            open(fp, "w", encoding="utf-8").write(txt)

shutil.make_archive("netlify_dist", "zip", "netlify_dist")
token = input("Paste Netlify Token & press Enter: ").strip()

print("Uploading zip directly to Netlify API...", flush=True)
req = urllib.request.Request(
    "https://api.netlify.com/api/v1/sites",
    data=open("netlify_dist.zip", "rb").read(),
    headers={
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/zip"
    },
    method="POST"
)
with urllib.request.urlopen(req) as resp:
    site = json.loads(resp.read().decode())

live_url = site.get("ssl_url") or site.get("url")
print(f"\n🚀 LIVE NETLIFY URL: {live_url}", flush=True)
print(f"🔗 BACKEND TUNNEL:   {tunnel_url}", flush=True)
print("Keep this terminal open while testing or recording!", flush=True)
subprocess.Popen(["firefox", live_url], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
