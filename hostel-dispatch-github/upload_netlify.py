import json, os, re, shutil, subprocess, urllib.error, urllib.request

print("Files in ~/hostel-dispatch-agent:", os.listdir("."), flush=True)

txt = open("cloudflared.log").read() if os.path.exists("cloudflared.log") else ""
m = re.search(r"https://[a-z0-9-]+\.trycloudflare\.com", txt)
if not m:
    raise RuntimeError("No active tunnel URL found in cloudflared.log — run python3 deploy_live.py first.")
tunnel_url = m.group(0)
print(f"✓ Using active tunnel: {tunnel_url}", flush=True)

if os.path.exists("netlify_dist"):
    shutil.rmtree("netlify_dist")
os.makedirs("netlify_dist", exist_ok=True)

# 1. Search recursively for index.html or any non-video .html file
html_found = None
for root, dirs, files in os.walk("."):
    dirs[:] = [d for d in dirs if d not in ("venv", ".git", "__pycache__", "netlify_dist")]
    for fn in files:
        if fn == "index.html" or (fn.endswith(".html") and not fn.startswith(("message_flow", "workflow_video"))):
            html_found = (root, fn)
            break
    if html_found:
        break

if html_found:
    src_dir, entry_html = html_found
    for fn in os.listdir(src_dir):
        fp = os.path.join(src_dir, fn)
        if os.path.isfile(fp) and fn.endswith((".html", ".js", ".css", ".svg")) and not fn.startswith(("message_flow", "workflow_video")):
            dst_name = "index.html" if fn == entry_html else fn
            shutil.copy2(fp, os.path.join("netlify_dist", dst_name))
    print(f"✓ Packaged frontend from {src_dir}/{entry_html}", flush=True)
else:
    # 2. Fallback: extract inline HTML string embedded inside app.py / main.py
    extracted = False
    for py_fn in os.listdir("."):
        if py_fn.endswith(".py") and py_fn not in ("deploy_live.py", "upload_netlify.py", "test_suite.py"):
            code = open(py_fn, encoding="utf-8", errors="ignore").read()
            m_html = re.search(r"(<!DOCTYPE html>.*?</html>)", code, re.DOTALL | re.IGNORECASE)
            if m_html:
                open("netlify_dist/index.html", "w", encoding="utf-8").write(m_html.group(1))
                print(f"✓ Extracted inline HTML UI from {py_fn}", flush=True)
                extracted = True
                break
    if not extracted:
        raise RuntimeError(f"Could not find any HTML UI in {os.listdir('.')}")

# 3. Point all /api/ calls to the live Cloudflare tunnel
for fn in os.listdir("netlify_dist"):
    if fn.endswith((".html", ".js")):
        fp = os.path.join("netlify_dist", fn)
        c = open(fp, encoding="utf-8").read()
        for q in ('"', "'", "`"):
            c = c.replace(f"{q}/api/", f"{q}{tunnel_url}/api/")
            c = c.replace(f"{q}http://127.0.0.1:8000/api/", f"{q}{tunnel_url}/api/")
            c = c.replace(f"{q}http://localhost:8000/api/", f"{q}{tunnel_url}/api/")
        open(fp, "w", encoding="utf-8").write(c)

shutil.make_archive("netlify_dist", "zip", "netlify_dist")
print("✓ Built netlify_dist.zip:", os.listdir("netlify_dist"), flush=True)

token = input("Paste Netlify Token & press Enter: ").strip()
req = urllib.request.Request(
    "https://api.netlify.com/api/v1/sites",
    data=open("netlify_dist.zip", "rb").read(),
    headers={"Authorization": f"Bearer {token}", "Content-Type": "application/zip"},
    method="POST",
)
try:
    with urllib.request.urlopen(req) as resp:
        site = json.loads(resp.read().decode())
    live_url = site.get("ssl_url") or site.get("url")
    print(f"\n🚀 LIVE NETLIFY URL: {live_url}", flush=True)
    subprocess.Popen(["firefox", live_url], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
except urllib.error.HTTPError as e:
    print(f"\nNetlify API Error {e.code}: {e.read().decode()}", flush=True)
