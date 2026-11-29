# Desktop frames for manual section 7, through cc-free's own computer-control helper:
# only the windows of TextEdit and of the recording cc-free window are captured; everything else stays blank.
# Window titles are never printed or stored.
#   python3 desk_rec.py <out dir> <recording chrome pid,...>   (stops when <out dir>/STOP exists)
import base64, json, os, socket, sys, time

OUT = sys.argv[1]
PIDS = {int(p) for p in sys.argv[2].split(",") if p}
SOCK = os.path.expanduser("~/.cc-free/gui/computer/helper.sock")
os.makedirs(OUT, exist_ok=True)


def call(req, timeout=10):
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.settimeout(timeout)
    try:
        s.connect(SOCK)
        s.sendall((json.dumps(req) + "\n").encode())
        data = b""
        while not data.endswith(b"\n"):
            c = s.recv(1 << 20)
            if not c:
                break
            data += c
    finally:
        s.close()
    return json.loads(data.decode())


frames = []
last = None
while not os.path.exists(os.path.join(OUT, "STOP")):
    try:
        ws = call({"cmd": "windows"}).get("windows", [])
    except (OSError, ValueError):
        time.sleep(0.5)
        continue
    wids = [w["wid"] for w in ws if w.get("bundle") == "com.apple.TextEdit" or w.get("pid") in PIDS]
    if not wids:
        time.sleep(0.4)
        continue
    try:
        r = call({"cmd": "capture", "wids": wids, "width": 1600, "quality": 0.8}, timeout=15)
    except (OSError, ValueError):
        time.sleep(0.5)
        continue
    if not r.get("jpeg"):
        time.sleep(0.5)
        continue
    now = time.time()
    if last is not None and frames:
        frames[-1][1] = now - last
    name = os.path.join(OUT, "d%05d.jpg" % len(frames))
    with open(name, "wb") as f:
        f.write(base64.b64decode(r["jpeg"]))
    frames.append([name, 0.5])
    last = now
    time.sleep(0.35)

with open(os.path.join(OUT, "list.txt"), "w") as f:
    for n, d in frames:
        f.write("file '%s'\nduration %.3f\n" % (n, max(d, 0.05)))
    if frames:
        f.write("file '%s'\n" % frames[-1][0])
print("frames:", len(frames))
