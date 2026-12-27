"""Descargador: servidor local para bajar audio y vídeo de un enlace en el formato que elijas.

Se arranca con INICIAR.bat (o `python server.py`) y abre http://127.0.0.1:8765 en el navegador.
Descarga siempre la mejor calidad que ofrece la web (yt-dlp) y convierte con ffmpeg:
- si el formato elegido admite los códecs originales, copia sin recodificar (cero pérdida);
- si no, recodifica con ajustes de calidad máxima.
Solo escucha en 127.0.0.1: no es accesible desde fuera de este PC.
"""
import glob
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import urllib.parse
import uuid
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import yt_dlp

HOST, PORT = "127.0.0.1", 8765
if "--port" in sys.argv:          # para pruebas: python server.py --port 8766
    PORT = int(sys.argv[sys.argv.index("--port") + 1])
BASE = os.path.dirname(os.path.abspath(__file__))
TEMP = os.path.join(BASE, "_temp", str(PORT))   # una carpeta por copia abierta
ALLOWED_HOSTS = {f"127.0.0.1:{PORT}", f"localhost:{PORT}"}


# ---------------------------------------------------------------- ffmpeg
def find_tool(name):
    p = shutil.which(name)
    if p:
        return p
    pats = [
        os.path.expandvars(rf"%LOCALAPPDATA%\Microsoft\WinGet\Packages\*FFmpeg*\*\bin\{name}.exe"),
        os.path.expandvars(rf"%LOCALAPPDATA%\Microsoft\WinGet\Links\{name}.exe"),
        rf"C:\ffmpeg\bin\{name}.exe",
    ]
    for pat in pats:
        hits = glob.glob(pat)
        if hits:
            return hits[0]
    return None


FFMPEG, FFPROBE = find_tool("ffmpeg"), find_tool("ffprobe")
NODE = find_tool("node")

# ---------------------------------------------------------------- formatos
# copy: códecs de origen que el formato admite tal cual (sin pérdida)
AUDIO = {
    "mp3":  {"ext": "mp3",  "copy": {"mp3"},    "args": ["-c:a", "libmp3lame", "-b:a", "320k", "-ac", "2"]},
    "wav":  {"ext": "wav",  "copy": set(),      "args": ["-c:a", "pcm_s24le"]},
    "flac": {"ext": "flac", "copy": {"flac"},   "args": ["-c:a", "flac", "-compression_level", "8",
                                                         "-sample_fmt", "s32", "-bits_per_raw_sample", "24"]},
    "m4a":  {"ext": "m4a",  "copy": {"aac"},    "args": ["-c:a", "aac", "-b:a", "320k"]},
    "aac":  {"ext": "aac",  "copy": {"aac"},    "args": ["-c:a", "aac", "-b:a", "320k"]},
    "opus": {"ext": "opus", "copy": {"opus"},   "args": ["-c:a", "libopus", "-b:a", "320k"]},
    "ogg":  {"ext": "ogg",  "copy": {"vorbis"}, "args": ["-c:a", "libvorbis", "-q:a", "10"]},
    "aiff": {"ext": "aiff", "copy": set(),      "args": ["-c:a", "pcm_s24be"]},
    "alac": {"ext": "m4a",  "copy": {"alac"},   "args": ["-c:a", "alac", "-sample_fmt", "s32p"]},
    "wma":  {"ext": "wma",  "copy": {"wmav2"},  "args": ["-c:a", "wmav2", "-b:a", "256k", "-ac", "2"]},
}
X264 = ["-c:v", "libx264", "-crf", "15", "-preset", "medium"]
VIDEO = {
    "mp4":  {"ext": "mp4",  "vcopy": {"h264", "hevc", "av1", "vp9"}, "venc": X264,
             "acopy": {"aac", "mp3", "alac"}, "aenc": ["-c:a", "aac", "-b:a", "320k"],
             "extra": ["-movflags", "+faststart"]},
    "mkv":  {"ext": "mkv",  "vcopy": "*", "venc": X264, "acopy": "*", "aenc": [], "extra": []},
    "webm": {"ext": "webm", "vcopy": {"vp9", "vp8", "av1"},
             "venc": ["-c:v", "libvpx-vp9", "-crf", "15", "-b:v", "0", "-row-mt", "1",
                      "-deadline", "good", "-cpu-used", "4"],
             "acopy": {"opus", "vorbis"}, "aenc": ["-c:a", "libopus", "-b:a", "320k"], "extra": []},
    "mov":  {"ext": "mov",  "vcopy": {"h264", "hevc", "prores", "mjpeg"}, "venc": X264,
             "acopy": {"aac", "alac", "pcm_s16le", "pcm_s24le"}, "aenc": ["-c:a", "aac", "-b:a", "320k"],
             "extra": ["-movflags", "+faststart"]},
    "avi":  {"ext": "avi",  "vcopy": {"h264", "mpeg4", "mjpeg"}, "venc": X264,
             "acopy": {"mp3", "pcm_s16le"}, "aenc": ["-c:a", "libmp3lame", "-b:a", "320k"], "extra": []},
}

# ---------------------------------------------------------------- trabajos
JOBS = {}
LOCK = threading.Lock()
CANCEL = set()   # trabajos que el usuario ha cancelado
PROCS = {}       # ffmpeg en marcha por trabajo


class Cancelado(Exception):
    pass


def check_cancel(jid):
    if jid in CANCEL:
        raise Cancelado()


def set_job(jid, **kw):
    with LOCK:
        JOBS[jid].update(kw)


def ydl_opts(extra=None):
    o = {
        "quiet": True,
        "no_warnings": True,
        "noplaylist": True,
        "ffmpeg_location": os.path.dirname(FFMPEG) if FFMPEG else None,
        "concurrent_fragment_downloads": 4,
        "retries": 5,
    }
    if NODE:
        o["js_runtimes"] = {"node": {"path": NODE}}
    o.update(extra or {})
    return o


def clean_name(s):
    s = re.sub(r'[<>:"/\\|?*\x00-\x1f]', " ", s or "descarga")
    s = re.sub(r"\s+", " ", s).strip(" .")
    return (s or "descarga")[:150]


def probe(path):
    out = subprocess.run([FFPROBE, "-v", "error", "-show_entries",
                          "stream=codec_type,codec_name:format=duration", "-of", "json", path],
                         capture_output=True, text=True, encoding="utf-8", errors="replace")
    d = json.loads(out.stdout or "{}")
    v = next((s["codec_name"] for s in d.get("streams", []) if s.get("codec_type") == "video"
              and s.get("codec_name") not in ("mjpeg", "png")), None)
    a = next((s["codec_name"] for s in d.get("streams", []) if s.get("codec_type") == "audio"), None)
    dur = float(d.get("format", {}).get("duration") or 0)
    return v, a, dur


def run_ffmpeg(jid, args, duration, label):
    cmd = [FFMPEG, "-hide_banner", "-y", "-nostats", "-progress", "pipe:1"] + args
    check_cancel(jid)
    p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                         encoding="utf-8", errors="replace")
    PROCS[jid] = p
    err = []
    t = threading.Thread(target=lambda: err.extend(p.stderr.readlines()), daemon=True)
    t.start()
    for line in p.stdout:
        if line.startswith("out_time_us=") and duration > 0:
            try:
                sec = int(line.split("=")[1]) / 1e6
                set_job(jid, progress=min(99, 50 + sec / duration * 49), stage=label)
            except ValueError:
                pass
    p.wait()
    t.join(timeout=2)
    PROCS.pop(jid, None)
    check_cancel(jid)
    if p.returncode != 0:
        raise RuntimeError("ffmpeg: " + "".join(err[-6:]).strip()[-400:])


def worker(jid, url, fmt):
    d = os.path.join(TEMP, jid)
    os.makedirs(d, exist_ok=True)
    is_audio = fmt in AUDIO
    try:
        def hook(h):
            check_cancel(jid)
            if h.get("status") == "downloading":
                tot = h.get("total_bytes") or h.get("total_bytes_estimate") or 0
                done = h.get("downloaded_bytes") or 0
                info = h.get("info_dict") or {}
                part = "audio" if info.get("vcodec") in (None, "none") else "vídeo"
                pct = done / tot * 100 if tot else 0
                set_job(jid, progress=pct * 0.5, stage=f"Descargando {part}… {pct:.0f}%")

        set_job(jid, stage="Buscando la mejor calidad…", progress=1)
        opts = ydl_opts({
            "format": "ba/b" if is_audio else "bv*+ba/b",
            "outtmpl": os.path.join(d, "src.%(ext)s"),
            "merge_output_format": "mkv",
            "progress_hooks": [hook],
            "postprocessor_hooks": [lambda h: check_cancel(jid)],
        })
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(url, download=True)
        check_cancel(jid)
        if info.get("_type") == "playlist":
            raise RuntimeError("Es una lista: pega el enlace de un solo vídeo.")
        src = next((f for f in glob.glob(os.path.join(d, "src.*")) if not f.endswith(".part")), None)
        if not src:
            raise RuntimeError("No se pudo descargar el archivo.")
        title = clean_name(info.get("title"))
        vcodec, acodec, dur = probe(src)
        dur = dur or float(info.get("duration") or 0)
        meta = ["-metadata", f"title={info.get('title') or title}"]
        if info.get("uploader"):
            meta += ["-metadata", f"artist={info['uploader']}"]

        if is_audio:
            spec = AUDIO[fmt]
            if not acodec:
                raise RuntimeError("Este enlace no tiene audio.")
            out = os.path.join(d, f"{title}.{spec['ext']}")
            ca = ["-c:a", "copy"] if acodec in spec["copy"] else spec["args"]
            mode = "copia directa" if acodec in spec["copy"] else "convertido"
            run_ffmpeg(jid, ["-i", src, "-map", "0:a:0", "-vn", *ca, *meta, out], dur,
                       f"Creando {fmt.upper()}…")
        else:
            spec = VIDEO[fmt]
            if not vcodec:
                raise RuntimeError("Este enlace no tiene vídeo (prueba con un formato de audio).")
            vcopy = spec["vcopy"] == "*" or vcodec in spec["vcopy"]
            cv = ["-c:v", "copy"] if vcopy else spec["venc"]
            if vcopy and vcodec == "hevc" and fmt in ("mp4", "mov"):
                cv = cv + ["-tag:v", "hvc1"]
            maps = ["-map", "0:v:0"]
            ca = []
            if acodec:
                maps += ["-map", "0:a:0"]
                acp = spec["acopy"] == "*" or acodec in spec["acopy"]
                ca = ["-c:a", "copy"] if acp else spec["aenc"]
            out = os.path.join(d, f"{title}.{spec['ext']}")
            mode = "copia directa" if vcopy else "recodificado"
            label = f"Creando {fmt.upper()}…" if vcopy else f"Recodificando a {fmt.upper()} (tarda más)…"
            run_ffmpeg(jid, ["-i", src, *maps, *cv, *ca, *spec["extra"], *meta, out], dur, label)

        os.remove(src)
        size = os.path.getsize(out)
        set_job(jid, state="done", progress=100, stage="Listo", file=out,
                name=os.path.basename(out), size=size, mode=mode)
    except Exception as e:  # noqa: BLE001
        if jid in CANCEL:
            set_job(jid, state="cancelled", stage="Cancelada")
        else:
            msg = str(e)
            msg = re.sub(r"\x1b\[[0-9;]*m", "", msg).replace("ERROR: ", "")
            set_job(jid, state="error", stage=msg[:500])
        borrar(d)
    finally:
        PROCS.pop(jid, None)


def borrar(d):
    # en Windows un archivo recién cerrado puede tardar un momento en soltarse
    for _ in range(10):
        shutil.rmtree(d, ignore_errors=True)
        if not os.path.exists(d):
            return
        time.sleep(0.5)


def cancelar(jid):
    with LOCK:
        j = JOBS.get(jid)
        if not j or j.get("state") != "running":
            return False
        CANCEL.add(jid)
        j["stage"] = "Cancelando…"
    p = PROCS.get(jid)
    if p and p.poll() is None:
        p.kill()
    return True


def get_info(url):
    with yt_dlp.YoutubeDL(ydl_opts({"skip_download": True})) as ydl:
        info = ydl.extract_info(url, download=False)
    if info.get("_type") == "playlist":
        raise RuntimeError("Es una lista: pega el enlace de un solo vídeo.")
    fmts = info.get("formats") or [info]
    vids = [f for f in fmts if f.get("vcodec") not in (None, "none") and f.get("height")]
    auds = [f for f in fmts if f.get("acodec") not in (None, "none")]
    best = max(vids, key=lambda f: (f.get("height") or 0, f.get("fps") or 0), default=None)
    abr = max((f.get("abr") or 0 for f in auds), default=0)
    return {
        "title": info.get("title"),
        "uploader": info.get("uploader") or info.get("channel"),
        "duration": info.get("duration"),
        "thumbnail": info.get("thumbnail"),
        "site": info.get("extractor_key"),
        "has_video": bool(vids) or info.get("vcodec") not in (None, "none"),
        "has_audio": bool(auds) or info.get("acodec") not in (None, "none"),
        "max_height": best.get("height") if best else None,
        "max_fps": best.get("fps") if best else None,
        "audio_kbps": round(abr) if abr else None,
    }


# ---------------------------------------------------------------- http
class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _ok_host(self):
        return self.headers.get("Host", "") in ALLOWED_HOSTS

    def _json(self, code, obj):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _body(self):
        n = int(self.headers.get("Content-Length") or 0)
        return json.loads(self.rfile.read(n) or b"{}")

    def do_GET(self):
        if not self._ok_host():
            return self._json(403, {"error": "host"})
        path = urllib.parse.urlparse(self.path).path
        if path in ("/", "/index.html"):
            body = open(os.path.join(BASE, "index.html"), "rb").read()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            return self.wfile.write(body)
        if path == "/api/ping":
            return self._json(200, {"ok": True, "ffmpeg": bool(FFMPEG), "node": bool(NODE),
                                    "ytdlp": yt_dlp.version.__version__})
        m = re.fullmatch(r"/api/job/([0-9a-f]{32})", path)
        if m:
            with LOCK:
                j = dict(JOBS.get(m.group(1)) or {})
            if not j:
                return self._json(404, {"error": "no existe"})
            j.pop("file", None)
            return self._json(200, j)
        m = re.fullmatch(r"/api/file/([0-9a-f]{32})", path)
        if m:
            return self._send_file(m.group(1))
        self._json(404, {"error": "no encontrado"})

    def do_POST(self):
        # cabecera propia: obliga a una petición del propio navegador local (bloquea webs ajenas)
        if not self._ok_host() or self.headers.get("X-Descargador") != "1":
            return self._json(403, {"error": "no permitido"})
        path = urllib.parse.urlparse(self.path).path
        m = re.fullmatch(r"/api/cancel/([0-9a-f]{32})", path)
        if m:
            return self._json(200, {"ok": cancelar(m.group(1))})
        try:
            data = self._body()
        except ValueError:
            return self._json(400, {"error": "JSON inválido"})
        url = (data.get("url") or "").strip()
        if not re.match(r"^https?://", url):
            return self._json(400, {"error": "Pega un enlace que empiece por http:// o https://"})
        if path == "/api/info":
            try:
                return self._json(200, get_info(url))
            except Exception as e:  # noqa: BLE001
                msg = re.sub(r"\x1b\[[0-9;]*m", "", str(e)).replace("ERROR: ", "")
                return self._json(422, {"error": msg[:500]})
        if path == "/api/start":
            fmt = (data.get("fmt") or "").lower()
            if fmt not in AUDIO and fmt not in VIDEO:
                return self._json(400, {"error": "formato desconocido"})
            jid = uuid.uuid4().hex
            with LOCK:
                JOBS[jid] = {"id": jid, "fmt": fmt, "state": "running", "progress": 0,
                             "stage": "Empezando…", "created": time.time()}
            threading.Thread(target=worker, args=(jid, url, fmt), daemon=True).start()
            return self._json(200, {"id": jid})
        self._json(404, {"error": "no encontrado"})

    def _send_file(self, jid):
        with LOCK:
            j = dict(JOBS.get(jid) or {})
        f = j.get("file")
        if j.get("state") != "done" or not f or not os.path.exists(f):
            return self._json(404, {"error": "archivo no disponible"})
        name = j["name"]
        ascii_name = re.sub(r"[^A-Za-z0-9._ -]", "_", name)
        self.send_response(200)
        self.send_header("Content-Type", "application/octet-stream")
        self.send_header("Content-Length", str(os.path.getsize(f)))
        self.send_header("Content-Disposition",
                         f"attachment; filename=\"{ascii_name}\"; filename*=UTF-8''{urllib.parse.quote(name)}")
        self.end_headers()
        try:
            with open(f, "rb") as fh:
                shutil.copyfileobj(fh, self.wfile, 1024 * 1024)
        except (ConnectionError, OSError):
            return
        # entregado: se borra la copia temporal
        shutil.rmtree(os.path.dirname(f), ignore_errors=True)
        set_job(jid, state="sent")


def main():
    if not FFMPEG or not FFPROBE:
        print("No encuentro ffmpeg. Instálalo con:  winget install Gyan.FFmpeg")
        input("Pulsa Enter para salir")
        sys.exit(1)
    shutil.rmtree(TEMP, ignore_errors=True)
    os.makedirs(TEMP, exist_ok=True)
    url = f"http://{HOST}:{PORT}/"
    try:
        srv = ThreadingHTTPServer((HOST, PORT), Handler)
    except OSError:
        print("Ya estaba abierto. Abriendo el navegador…")
        webbrowser.open(f"{url}?v={int(time.time())}")
        return
    print(f"Descargador en marcha: {url}")
    print("Deja esta ventana abierta mientras lo uses. Para cerrarlo, cierra la ventana.")
    if "--no-browser" not in sys.argv:
        threading.Timer(0.8, lambda: webbrowser.open(f"{url}?v={int(time.time())}")).start()
    srv.serve_forever()


if __name__ == "__main__":
    main()
