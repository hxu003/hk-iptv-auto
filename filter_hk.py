import os
import subprocess
from concurrent.futures import ThreadPoolExecutor, as_completed
from urllib.parse import urlparse
import urllib.request

KEYWORDS = [
    "HK", "TVB", "VIUTV", "HOY", "RTHK",
    "翡翠", "明珠", "無線", "无线", "港台", "香港", "有線", "有线", "NOW", "鳳凰", "凤凰"
]
USER_AGENT = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
HTTP_TIMEOUT = 6
FFPROBE_TIMEOUT = 8
MAX_WORKERS = 12


def fetch_text(url: str) -> str:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=HTTP_TIMEOUT) as resp:
        raw = resp.read()
    for enc in ("utf-8", "utf-8-sig", "gb18030", "latin1"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return ""


def matches_hk(extinf: str, url: str) -> bool:
    haystack = f"{extinf} {url}".upper()
    return any(kw.upper() in haystack for kw in KEYWORDS)


def parse_m3u(content: str):
    lines = [line.strip() for line in content.splitlines() if line.strip()]
    entries = []
    current_extinf = None
    for line in lines:
        if line.startswith("#EXTINF:"):
            current_extinf = line
        elif not line.startswith("#") and current_extinf:
            entries.append((current_extinf, line))
            current_extinf = None
    return entries


def check_stream(entry):
    extinf, url = entry
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https", "rtmp", "rtsp"):
        return None

    if parsed.scheme in ("http", "https"):
        try:
            req = urllib.request.Request(
                url,
                headers={"User-Agent": USER_AGENT, "Referer": f"{parsed.scheme}://{parsed.netloc}/"},
                method="GET",
            )
            with urllib.request.urlopen(req, timeout=HTTP_TIMEOUT) as resp:
                status = getattr(resp, "status", 200)
                if status >= 400:
                    return None
        except Exception:
            return None

    cmd = [
        "ffprobe",
        "-v", "error",
        "-user_agent", USER_AGENT,
        "-analyzeduration", "2000000",
        "-probesize", "2000000",
        "-show_streams",
        "-of", "default=noprint_wrappers=1",
        url,
    ]
    try:
        proc = subprocess.run(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            timeout=FFPROBE_TIMEOUT,
        )
        if proc.returncode == 0 and ("codec_type=video" in proc.stdout or "codec_type=audio" in proc.stdout):
            return (extinf, url)
    except Exception:
        return None
    return None


def main():
    sources_file = "sources.txt"
    if not os.path.exists(sources_file):
        raise FileNotFoundError("Missing sources.txt")

    with open(sources_file, "r", encoding="utf-8") as f:
        urls = [
            line.strip() for line in f
            if line.strip() and not line.strip().startswith("#")
        ]

    seen_urls = set()
    candidates = []

    for src in urls:
        try:
            text = fetch_text(src)
            for extinf, stream_url in parse_m3u(text):
                if stream_url in seen_urls:
                    continue
                if matches_hk(extinf, stream_url):
                    seen_urls.add(stream_url)
                    candidates.append((extinf, stream_url))
        except Exception as e:
            print(f"[WARN] Failed to fetch source {src}: {e}")

    print(f"Found {len(candidates)} unique HK candidate streams. Probing...")

    valid_entries = []
    with ThreadPoolExecutor(max_workers=MAX_WORKERS) as pool:
        futures = {pool.submit(check_stream, item): item for item in candidates}
        for fut in as_completed(futures):
            res = fut.result()
            if res:
                valid_entries.append(res)

    valid_entries.sort(key=lambda x: x[0])

    os.makedirs("dist", exist_ok=True)
    out_path = os.path.join("dist", "hk.m3u")
    with open(out_path, "w", encoding="utf-8") as f:
        f.write("#EXTM3U\n")
        for extinf, stream_url in valid_entries:
            f.write(f"{extinf}\n{stream_url}\n")

    print(f"Wrote {len(valid_entries)} playable channels to {out_path}")


if __name__ == "__main__":
    main()
